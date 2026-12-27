"""Answers travel time questions from earlier searches, Transitous or, failing both, the distance."""

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched

from travel_time_mcp.config import Settings
from travel_time_mcp.geo import METERS_PER_DEGREE, distance_m, meters_per_degree_lon
from travel_time_mcp.metrics import Metrics
from travel_time_mcp.models import Basis, CacheStatus, Destination, Mode, Point, TravelTime, TravelTimes
from travel_time_mcp.storage import DAY_SECONDS, Coordinate, Storage, StoredSearch, coordinate
from travel_time_mcp.transitous import RoutingUnavailableError, Transitous

_KMH_TO_M_PER_MINUTE = 1000 / 60
_WEEK = timedelta(weeks=1)
_SATURDAY, _SUNDAY = 5, 6

_TOP_SPEED_KMH = {Mode.WALK: 8, Mode.BIKE: 40, Mode.CAR: 150}
"""Faster than anyone averages in a straight line. Destinations beyond this are not worth a request."""

CAR_NOTE = "Car times ignore traffic and parking: treat them as a lower bound."
ROUGH_NOTE = "Times marked straight_line are rough guesses from the distance."


class QuestionError(ValueError):
    """The question cannot be answered as asked. The message is meant for the agent."""


@dataclass(frozen=True)
class _Routed:
    """A routed time; no minutes means that the destination is out of reach."""

    minutes: float | None
    offset_m: float | None = None
    """Distance to the origin of the earlier search; None if the search was made for this question."""


@dataclass
class _Lookup:
    """Outcome of the routing step. Destinations missing from ``routed`` have no answer."""

    routed: dict[Coordinate, _Routed]
    asked: bool = False
    failure: str | None = None


class TravelTimeService:
    """The logic behind the tools."""

    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        transitous: Transitous,
        metrics: Metrics,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Wire up the parts."""
        self._settings = settings
        self._storage = storage
        self._transitous = transitous
        self._metrics = metrics
        self._clock = clock
        # One fetch at a time: a second question about the same area then finds the first one's result.
        self._fetching = asyncio.Lock()

    async def travel_times(
        self,
        origin: Point,
        mode: Mode,
        max_minutes: int,
        destinations: Sequence[Destination],
        departure: datetime | None = None,
    ) -> TravelTimes:
        """Return the destinations within the limit, fastest first."""
        started = time.perf_counter()
        limit = self._settings.transit_max_minutes if mode is Mode.TRANSIT else self._settings.street_max_minutes
        if not 1 <= max_minutes <= limit:
            raise QuestionError(f"max_minutes must be between 1 and {limit} for mode {mode.value}.")

        distances = {coordinate(d.lat, d.lon): distance_m(origin.lat, origin.lon, d.lat, d.lon) for d in destinations}
        if mode is Mode.TRANSIT:
            lookup = await self._look_up_transit(origin, destinations, distances, departure)
        else:
            lookup = await self._look_up_street(origin, mode, max_minutes, destinations, distances)
        answer = self._answer(mode, max_minutes, destinations, distances, lookup)

        result = "fallback" if lookup.failure else "miss" if lookup.asked else "hit"
        self._storage.count_question(hit=result == "hit")
        self._metrics.questions.labels(mode.value, result).inc()
        self._metrics.question_seconds.labels(mode.value, result).observe(time.perf_counter() - started)
        return answer

    def cache_status(self) -> CacheStatus:
        """Return the state of the cache and the budget."""
        now = self._clock()
        hits, questions = self._storage.question_counts()
        return CacheStatus(
            searches=self._storage.search_count(now),
            questions=questions,
            hit_rate=round(hits / questions, 3) if questions else None,
            requests_last_24h=self._storage.requests_last_day(now),
            request_budget=self._settings.request_budget,
        )

    def time_slot(self, departure: datetime) -> str:
        """Return the slot whose searches are interchangeable with this departure."""
        local = departure.astimezone(self._settings.timezone)
        if not self._settings.day_start_hour <= local.hour < self._settings.night_start_hour:
            return "night"
        if local.weekday() == _SATURDAY:
            return "saturday"
        if local.weekday() == _SUNDAY:
            return "sunday"
        return "weekday_day" if local.hour < self._settings.evening_start_hour else "weekday_evening"

    def _departure(self, requested: datetime | None) -> datetime:
        """Return the departure to search for, always within the coming week.

        Timetables cover only a limited period. A date outside it would come back empty, and that would
        then be cached for the whole slot.
        """
        zone = self._settings.timezone
        now = datetime.fromtimestamp(self._clock(), zone)
        if requested is None:
            return now
        local = requested.replace(tzinfo=zone) if requested.tzinfo is None else requested.astimezone(zone)
        # Same zone on both sides, so this counts in local time and keeps the hour across a clock change.
        return local - (local - now) // _WEEK * _WEEK

    async def _look_up_transit(
        self,
        origin: Point,
        destinations: Sequence[Destination],
        distances: dict[Coordinate, float],
        requested: datetime | None,
    ) -> _Lookup:
        departure = self._departure(requested)
        slot = self.time_slot(departure)
        search = self._nearest_transit(origin, slot)
        if search is not None:
            return _Lookup(self._via_stops(search.id, search.offset_m, destinations, distances))
        async with self._fetching:
            search = self._nearest_transit(origin, slot)
            if search is not None:
                return _Lookup(self._via_stops(search.id, search.offset_m, destinations, distances))
            try:
                stops = await self._transitous.reachable_stops(origin, departure)
            except RoutingUnavailableError as error:
                return _Lookup({}, failure=str(error))
            now = self._clock()
            expires_at = now + self._settings.transit_expiry_days * DAY_SECONDS
            search_id = self._storage.save_transit_search(origin.lat, origin.lon, slot, stops, now, expires_at)
        return _Lookup(self._via_stops(search_id, None, destinations, distances), asked=True)

    def _nearest_transit(self, origin: Point, slot: str) -> StoredSearch | None:
        radius = self._settings.reuse_radius_m
        found = self._storage.searches_near(origin.lat, origin.lon, Mode.TRANSIT, slot, radius, self._clock())
        return found[0] if found else None

    def _via_stops(
        self,
        search_id: int,
        offset_m: float | None,
        destinations: Sequence[Destination],
        distances: dict[Coordinate, float],
    ) -> dict[Coordinate, _Routed]:
        """Add the last walk to the time to each stop; walking the whole way competes with that."""
        reachable = self._storage.reachable_stops(search_id)
        max_walk = self._settings.last_walk_max_m
        routed = {}
        for d in destinations:
            key = coordinate(d.lat, d.lon)
            if key in routed:
                continue
            best = self._walk_minutes(distances[key])
            # Flat-earth distance: exact enough over 800 m, and this loop sees tens of thousands of stops.
            m_per_lon = meters_per_degree_lon(d.lat)
            for stop_id, lat, lon in self._storage.stops_near(d.lat, d.lon, max_walk):
                to_stop = reachable.get(stop_id)
                if to_stop is None or to_stop >= best:
                    continue
                last_walk = (((lat - d.lat) * METERS_PER_DEGREE) ** 2 + ((lon - d.lon) * m_per_lon) ** 2) ** 0.5
                if last_walk <= max_walk:
                    best = min(best, to_stop + self._walk_minutes(last_walk))
            routed[key] = _Routed(best, offset_m)
        return routed

    async def _look_up_street(
        self,
        origin: Point,
        mode: Mode,
        max_minutes: int,
        destinations: Sequence[Destination],
        distances: dict[Coordinate, float],
    ) -> _Lookup:
        points = {coordinate(d.lat, d.lon): Point(lat=d.lat, lon=d.lon) for d in destinations}
        lookup = _Lookup(self._stored_street_times(origin, mode, points))
        max_distance = max_minutes * _TOP_SPEED_KMH[mode] * _KMH_TO_M_PER_MINUTE
        for key in points.keys() - lookup.routed.keys():
            if distances[key] > max_distance:
                lookup.routed[key] = _Routed(None)
        if points.keys() <= lookup.routed.keys():
            return lookup
        async with self._fetching:
            lookup.routed |= self._stored_street_times(origin, mode, points)
            missing = [key for key in points if key not in lookup.routed]
            for batch in batched(missing, self._settings.street_batch_size, strict=False):
                try:
                    seconds = await self._transitous.street_seconds(origin, mode, [points[key] for key in batch])
                except RoutingUnavailableError as error:
                    lookup.failure = str(error)
                    break
                lookup.asked = True
                times = dict(zip(batch, seconds, strict=True))
                now = self._clock()
                expires_at = now + self._settings.street_expiry_days * DAY_SECONDS
                self._storage.save_street_times(origin.lat, origin.lon, mode, times, now, expires_at)
                lookup.routed |= {key: _Routed(None if s is None else s / 60) for key, s in times.items()}
        return lookup

    def _stored_street_times(
        self, origin: Point, mode: Mode, points: dict[Coordinate, Point]
    ) -> dict[Coordinate, _Routed]:
        """Return stored times, each from the closest earlier search that has the destination."""
        found: dict[Coordinate, _Routed] = {}
        radius = self._settings.reuse_radius_m
        for search in self._storage.searches_near(origin.lat, origin.lon, mode, "", radius, self._clock()):
            if len(found) == len(points):
                break
            stored = self._storage.street_times(search.id)
            for key in points.keys() - found.keys():
                if key in stored:
                    seconds = stored[key]
                    found[key] = _Routed(None if seconds is None else seconds / 60, search.offset_m)
        return found

    def _answer(
        self,
        mode: Mode,
        max_minutes: int,
        destinations: Sequence[Destination],
        distances: dict[Coordinate, float],
        lookup: _Lookup,
    ) -> TravelTimes:
        results: list[TravelTime] = []
        not_reachable: list[str] = []
        unknown: list[str] = []
        unmatched = False
        for d in destinations:
            distance = distances[coordinate(d.lat, d.lon)]
            routed = lookup.routed.get(coordinate(d.lat, d.lon))
            minutes = routed.minutes if routed else None
            offset, tolerance = None, 0
            if routed is None or (minutes is None and self._probably_unmatched(mode, distance)):
                unmatched = unmatched or routed is not None
                minutes, basis = self._rough_minutes(mode, distance), Basis.STRAIGHT_LINE
            elif routed.offset_m is None:
                basis = Basis.FRESH
            else:
                basis, offset = Basis.NEARBY_SEARCH, round(routed.offset_m)
                # The same origin has no error to allow for.
                tolerance = self._settings.borderline_minutes if offset else 0
            # Compare what is shown: "30 minutes" must not be missing from a 30-minute answer.
            shown = None if minutes is None else round(minutes)
            if shown is not None and shown <= max_minutes + tolerance:
                results.append(
                    TravelTime(
                        id=d.id,
                        name=d.name,
                        minutes=shown,
                        basis=basis,
                        distance_m=round(distance),
                        search_offset_m=offset,
                        borderline=shown > max_minutes,
                    )
                )
            else:
                (unknown if routed is None else not_reachable).append(d.id)
        results.sort(key=lambda r: (r.minutes, r.distance_m))
        notes = [CAR_NOTE] if mode is Mode.CAR else []
        if lookup.failure:
            notes.append(f"{lookup.failure} {ROUGH_NOTE}")
        elif unmatched:
            notes.append(f"Some destinations could not be matched to a street. {ROUGH_NOTE}")
        return TravelTimes(
            mode=mode,
            max_minutes=max_minutes,
            results=results,
            not_reachable_count=len(not_reachable),
            not_reachable=not_reachable,
            unknown=unknown,
            notes=notes,
        )

    def _probably_unmatched(self, mode: Mode, meters: float) -> bool:
        """Tell a point off the street network from one that is too far.

        Transitous gives the same empty answer for both. If a place looks close and yet has no route within
        a search limit several times as long, the point is the likelier problem.
        """
        return self._rough_minutes(mode, meters) <= self._settings.street_max_minutes / 4

    def _walk_minutes(self, meters: float) -> float:
        return meters * self._settings.walk_detour_factor / self._settings.walk_m_per_minute

    def _rough_minutes(self, mode: Mode, meters: float) -> float:
        walk = self._walk_minutes(meters)
        match mode:
            case Mode.WALK:
                return walk
            case Mode.TRANSIT:
                return min(walk, meters / (self._settings.rough_transit_kmh * _KMH_TO_M_PER_MINUTE))
            case Mode.BIKE:
                return meters / (self._settings.rough_bike_kmh * _KMH_TO_M_PER_MINUTE)
            case Mode.CAR:
                return meters / (self._settings.rough_car_kmh * _KMH_TO_M_PER_MINUTE)
