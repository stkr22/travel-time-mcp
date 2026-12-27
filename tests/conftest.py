import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest

from travel_time_mcp.config import Settings
from travel_time_mcp.geo import METERS_PER_DEGREE, distance_m, meters_per_degree_lon
from travel_time_mcp.metrics import Metrics
from travel_time_mcp.models import Destination, Point
from travel_time_mcp.service import TravelTimeService
from travel_time_mcp.storage import Storage
from travel_time_mcp.transitous import Transitous

JUNGFERNSTIEG = Point(lat=53.5534, lon=9.9925)
BERLIN = ZoneInfo("Europe/Berlin")


def moved(origin: Point, north_m: float = 0, east_m: float = 0) -> Point:
    return Point(
        lat=origin.lat + north_m / METERS_PER_DEGREE, lon=origin.lon + east_m / meters_per_degree_lon(origin.lat)
    )


def place(id: str, origin: Point = JUNGFERNSTIEG, north_m: float = 0, east_m: float = 0) -> Destination:
    point = moved(origin, north_m, east_m)
    return Destination(id=id, lat=point.lat, lon=point.lon)


@dataclass
class FakeTransitous:
    """Answers like Transitous. Streets take 1 minute per 80 m of straight line."""

    stops: dict[str, tuple[Point, list[float | None]]] = field(default_factory=dict)
    """Location and minutes per departure (None: not reached); the last value repeats."""
    requests: list[httpx2.Request] = field(default_factory=list)
    status: int = 200
    down: bool = False
    unroutable: set[str] = field(default_factory=set)
    max_many: int = 128
    transit_searches: int = 0
    in_flight: int = 0

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        self.in_flight += 1
        try:
            await asyncio.sleep(0)
            # The real limit is three connections; the client promises to use one.
            return self._answer(request) if self.in_flight == 1 else httpx2.Response(429)
        finally:
            self.in_flight -= 1

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        if self.down:
            raise httpx2.ConnectError("down", request=request)
        if self.status != 200:
            return httpx2.Response(self.status, json={"error": "nope"})
        if request.url.path == "/api/v6/one-to-all":
            return self._one_to_all()
        assert request.url.path == "/api/v1/one-to-many"
        return self._one_to_many(json.loads(request.content))

    def _one_to_all(self) -> httpx2.Response:
        index = self.transit_searches % 4
        self.transit_searches += 1
        entries = []
        for stop_id, (point, minutes) in self.stops.items():
            value = minutes[min(index, len(minutes) - 1)]
            if value is not None:
                location = {"name": stop_id, "stopId": stop_id, "lat": point.lat, "lon": point.lon}
                entries.append({"place": location, "duration": value, "k": 1})
        return httpx2.Response(200, json={"one": {}, "all": entries})

    def _one_to_many(self, body: dict) -> httpx2.Response:
        if len(body["many"]) > self.max_many:
            return httpx2.Response(422, json={"error": "too many"})
        lat, lon = map(float, body["one"].split(";"))
        answer = []
        for many in body["many"]:
            seconds = distance_m(lat, lon, *map(float, many.split(";"))) / 80 * 60
            answer.append({} if many in self.unroutable or seconds > body["max"] else {"duration": seconds})
        return httpx2.Response(200, json=answer)


@dataclass
class Harness:
    service: TravelTimeService
    transitous: FakeTransitous
    storage: Storage
    now: float


@pytest.fixture
def fake() -> FakeTransitous:
    return FakeTransitous()


@pytest.fixture
def make_harness(tmp_path: Path, fake: FakeTransitous) -> Iterator[Callable[..., Harness]]:
    storages = []

    def make(**overrides: object) -> Harness:
        settings = Settings.model_validate({"database_path": tmp_path / "db.sqlite3", **overrides})
        storage = Storage(settings.database_path)
        storages.append(storage)
        metrics = Metrics()
        # A Tuesday evening, in the weekday_evening slot.
        start = datetime(2026, 12, 29, 19, 0, tzinfo=BERLIN).timestamp()

        def clock() -> float:
            return harness.now

        client = Transitous(settings, storage, metrics, clock, httpx2.MockTransport(fake))
        harness = Harness(TravelTimeService(settings, storage, client, metrics, clock), fake, storage, start)
        return harness

    yield make
    for storage in storages:
        storage.close()


@pytest.fixture
def harness(make_harness: Callable[..., Harness]) -> Harness:
    return make_harness()
