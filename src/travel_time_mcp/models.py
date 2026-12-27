"""Types shared by the tools, the service and the place sources."""

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field


class Mode(StrEnum):
    """How to travel."""

    TRANSIT = "transit"
    WALK = "walk"
    BIKE = "bike"
    CAR = "car"


class Basis(StrEnum):
    """How far to trust a travel time."""

    FRESH = "fresh"
    NEARBY_SEARCH = "nearby_search"
    STRAIGHT_LINE = "straight_line"


class Point(BaseModel):
    """A coordinate in WGS 84 degrees."""

    lat: Annotated[float, Field(ge=-90, le=90)]
    lon: Annotated[float, Field(ge=-180, le=180)]


class Destination(Point):
    """A place to reach."""

    id: Annotated[str, Field(min_length=1, description="Your identifier; results refer to it.")]
    name: str | None = None


class TravelTime(BaseModel):
    """The travel time to one destination."""

    id: str
    name: str | None = None
    minutes: int
    basis: Basis = Field(
        description="fresh: routed for this question. nearby_search: reused from an earlier search close by. "
        "straight_line: rough guess from the distance, because routing was unavailable."
    )
    distance_m: int = Field(description="Straight-line distance from the origin.")
    search_offset_m: int | None = Field(
        default=None, description="For nearby_search: distance between this origin and the earlier one."
    )
    borderline: bool = Field(
        default=False, description="Slightly over the limit, but within the error of reusing an earlier search."
    )


class TravelTimes(BaseModel):
    """The answer to a travel time question."""

    mode: Mode
    max_minutes: int
    results: list[TravelTime] = Field(description="Destinations within the limit, fastest first.")
    not_reachable_count: int = Field(description="Destinations that take longer than the limit.")
    not_reachable: list[str] | None = Field(
        default=None, description="Their ids. Omitted by reachable_places, where the list could be very long."
    )
    unknown: list[str] = Field(
        default_factory=list,
        description="Ids without an answer: routing was unavailable and they are too far away for a rough guess.",
    )
    notes: list[str] = Field(default_factory=list)
    attribution: str = (
        "Routing by Transitous, sources: https://transitous.org/sources/ - "
        "Map data © OpenStreetMap contributors: https://www.openstreetmap.org/copyright"
    )


class CacheStatus(BaseModel):
    """State of the cache and the request budget."""

    searches: int = Field(description="Stored searches that have not expired.")
    questions: int = Field(description="Questions answered since the database was created.")
    hit_rate: float | None = Field(description="Share of questions that needed no request; null before the first one.")
    requests_last_24h: int = Field(description="Requests sent to Transitous.")
    request_budget: int = Field(description="Requests allowed in any 24 hours.")
