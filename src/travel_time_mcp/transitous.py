"""Client for the two Transitous (MOTIS) endpoints the server uses.

API definition: https://github.com/motis-project/motis/blob/master/openapi.yaml
"""

import logging
import math
import statistics
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from importlib.metadata import version

import httpx2
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from travel_time_mcp.config import Settings
from travel_time_mcp.metrics import Metrics
from travel_time_mcp.models import Mode, Point
from travel_time_mcp.storage import Stop, Storage

log = logging.getLogger(__name__)

_MATCHING_DISTANCE_M = 250
_TOO_MANY_REQUESTS = 429
_SERVER_ERROR = 500


class RoutingUnavailableError(Exception):
    """No routed times right now. The message is meant for the agent."""


class _Place(BaseModel):
    stop_id: str | None = Field(default=None, alias="stopId")
    lat: float
    lon: float


class _ReachablePlace(BaseModel):
    place: _Place
    duration: float


class _Reachable(BaseModel):
    all: list[_ReachablePlace]


class _Duration(BaseModel):
    duration: float | None = None


_DURATIONS = TypeAdapter(list[_Duration])


class Transitous:
    """Sends requests within the budget.

    Requests must go out one at a time: Transitous answers 429 to more than three connections per client, and
    slows down clients above 20 requests a minute, which paces a sequence but fails a burst.
    """

    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        metrics: Metrics,
        clock: Callable[[], float] = time.time,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the client; ``transport`` replaces the network in tests."""
        self._settings = settings
        self._storage = storage
        self._metrics = metrics
        self._clock = clock
        self._paused_until = 0.0
        self._http = httpx2.AsyncClient(
            base_url=settings.transitous_url,
            headers={"User-Agent": f"travel-time-mcp/{version('travel-time-mcp')} (+{settings.contact})"},
            timeout=settings.request_timeout_seconds,
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close open connections."""
        await self._http.aclose()

    async def reachable_stops(self, origin: Point, departure: datetime) -> list[Stop]:
        """Return the median minutes to every stop, over several departures.

        A stop that a departure does not reach counts as infinitely far for that departure, so it is
        kept only if enough of them reach it.
        """
        interval = timedelta(minutes=self._settings.transit_departure_interval_minutes)
        departures = [departure + n * interval for n in range(self._settings.transit_departures)]
        self._require_budget(len(departures))
        minutes: dict[str, list[float]] = {}
        places: dict[str, _Place] = {}
        for index, moment in enumerate(departures):
            for entry in (await self._one_to_all(origin, moment)).all:
                if (stop_id := entry.place.stop_id) is None:
                    continue
                per_departure = minutes.setdefault(stop_id, [math.inf] * len(departures))
                per_departure[index] = min(per_departure[index], entry.duration)
                places[stop_id] = entry.place
        medians = {stop_id: statistics.median(values) for stop_id, values in minutes.items()}
        return [
            Stop(stop_id, places[stop_id].lat, places[stop_id].lon, median)
            for stop_id, median in medians.items()
            if math.isfinite(median)
        ]

    async def street_seconds(self, origin: Point, mode: Mode, destinations: Sequence[Point]) -> list[float | None]:
        """Return seconds per destination, in order; None if there is no route within the limit."""
        self._require_budget(1)
        body = {
            "one": f"{origin.lat};{origin.lon}",
            "many": [f"{point.lat};{point.lon}" for point in destinations],
            "mode": mode.value.upper(),
            "max": self._settings.street_max_minutes * 60,
            "maxMatchingDistance": _MATCHING_DISTANCE_M,
            "arriveBy": False,
        }
        content = await self._send("one-to-many", self._http.build_request("POST", "/api/v1/one-to-many", json=body))
        durations = _parse(_DURATIONS, content)
        if len(durations) != len(destinations):
            raise RoutingUnavailableError("Transitous returned an unexpected number of travel times.")
        return [entry.duration for entry in durations]

    async def _one_to_all(self, origin: Point, departure: datetime) -> _Reachable:
        params = {
            "one": f"{origin.lat},{origin.lon}",
            "time": departure.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "maxTravelTime": self._settings.transit_max_minutes,
            # A delay today must not end up in the cache.
            "realtimeMode": "OFF",
        }
        content = await self._send("one-to-all", self._http.build_request("GET", "/api/v6/one-to-all", params=params))
        return _parse(TypeAdapter(_Reachable), content)

    def _require_budget(self, count: int) -> None:
        now = self._clock()
        if now < self._paused_until:
            raise RoutingUnavailableError("Transitous failed a moment ago; it is asked again shortly.")
        if self._storage.requests_last_day(now) + count > self._settings.request_budget:
            raise RoutingUnavailableError("The daily request budget for Transitous is used up.")

    async def _send(self, endpoint: str, request: httpx2.Request) -> bytes:
        started = time.perf_counter()
        outcome = "error"
        self._storage.record_request(self._clock())
        try:
            response = await self._http.send(request)
            response.raise_for_status()
            outcome = "ok"
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            log.warning("Transitous %s answered %s: %.200s", endpoint, status, error.response.text)
            if status == _TOO_MANY_REQUESTS or status >= _SERVER_ERROR:
                self._pause()
            raise RoutingUnavailableError(f"Transitous answered with HTTP {status}.") from error
        except httpx2.HTTPError as error:
            log.warning("Transitous %s failed: %r", endpoint, error)
            self._pause()
            raise RoutingUnavailableError("Transitous could not be reached.") from error
        finally:
            self._metrics.requests.labels(endpoint, outcome).inc()
            self._metrics.request_seconds.labels(endpoint).observe(time.perf_counter() - started)
        return response.content

    def _pause(self) -> None:
        self._paused_until = self._clock() + self._settings.failure_cooldown_seconds


def _parse[T](adapter: TypeAdapter[T], content: bytes) -> T:
    try:
        return adapter.validate_json(content)
    except ValidationError as error:
        log.warning("Unexpected answer from Transitous: %s", error)
        raise RoutingUnavailableError("Transitous returned an answer in an unexpected format.") from error
