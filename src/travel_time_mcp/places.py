"""Where ``reachable_places`` gets its places. Another app needs only another ``PlaceSource``."""

import logging
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from travel_time_mcp.models import Destination

log = logging.getLogger(__name__)


class PlaceSourceError(Exception):
    """The places cannot be read. The message is meant for the agent."""


class PlaceSource(Protocol):
    """Provides all known places."""

    def places(self) -> list[Destination]:
        """Return the current places."""
        ...


class _Geometry(BaseModel):
    type: str
    coordinates: Any = None


class _Feature(BaseModel):
    id: str | int | None = None
    geometry: _Geometry | None
    properties: dict[str, Any] | None = None


class _FeatureCollection(BaseModel):
    type: Literal["FeatureCollection"]
    features: list[_Feature]


class GeoJsonPlaces:
    """Points from a GeoJSON file, read again whenever the file changes."""

    def __init__(self, path: Path) -> None:
        """Remember the path; the file is read on first use."""
        self._path = path
        self._version: tuple[int, int] | None = None
        self._places: list[Destination] = []

    def places(self) -> list[Destination]:
        """Return all point features."""
        try:
            stat = self._path.stat()
            version = (stat.st_mtime_ns, stat.st_size)
            if version != self._version:
                self._places = self._read()
                self._version = version
        except OSError as error:
            log.warning("Cannot read %s: %s", self._path, error)
            raise PlaceSourceError("The places file cannot be read.") from error
        except ValidationError as error:
            log.warning("Invalid places file %s: %s", self._path, error)
            raise PlaceSourceError("The places file is not a valid GeoJSON FeatureCollection.") from error
        return self._places

    def _read(self) -> list[Destination]:
        collection = _FeatureCollection.model_validate_json(self._path.read_bytes())
        places = []
        for index, feature in enumerate(collection.features):
            properties = feature.properties or {}
            name = properties.get("name")
            # Many exports have no feature id, and the agent needs something to refer to.
            identifier = next((v for v in (feature.id, properties.get("id"), name) if v not in (None, "")), index)
            try:
                if feature.geometry is None or feature.geometry.type != "Point":
                    raise ValueError("not a point")
                lon, lat = feature.geometry.coordinates[:2]
                places.append(
                    Destination(id=str(identifier), name=None if name is None else str(name), lat=lat, lon=lon)
                )
            except (TypeError, ValueError) as error:
                log.warning("Skipping feature %s in %s: %s", identifier, self._path, error)
        return places
