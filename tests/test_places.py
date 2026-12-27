import json
import os
from pathlib import Path

import pytest

from travel_time_mcp.places import GeoJsonPlaces, PlaceSourceError


def feature(coordinates: object, type: str = "Point", **rest: object) -> dict:
    return {"type": "Feature", "geometry": {"type": type, "coordinates": coordinates}, "properties": {}, **rest}


def write(path: Path, *features: dict) -> None:
    path.write_text(json.dumps({"type": "FeatureCollection", "features": list(features)}))


def test_reads_points_and_skips_the_rest(tmp_path: Path) -> None:
    path = tmp_path / "places.geojson"
    write(
        path,
        feature([9.9, 53.5], id=7, properties={"name": "Cafe"}),
        feature([9.8, 53.6, 12], properties={"name": "Museum"}),
        feature([9.7, 53.7], properties=None),
        feature([[9.9, 53.5], [9.8, 53.5]], type="LineString"),
        feature([9.9, 153.5], id="bad latitude"),
        feature("nonsense", id="bad coordinates"),
        {"type": "Feature", "geometry": None, "properties": {}},
    )
    places = GeoJsonPlaces(path).places()
    assert [(p.id, p.name, p.lat, p.lon) for p in places] == [
        ("7", "Cafe", 53.5, 9.9),
        ("Museum", "Museum", 53.6, 9.8),
        ("2", None, 53.7, 9.7),
    ]


def test_reads_the_file_again_after_a_change(tmp_path: Path) -> None:
    path = tmp_path / "places.geojson"
    write(path, feature([9.9, 53.5], id="a"))
    source = GeoJsonPlaces(path)
    assert [p.id for p in source.places()] == ["a"]
    write(path, feature([9.9, 53.5], id="b"))
    os.utime(path, (1, 1))
    assert [p.id for p in source.places()] == ["b"]


@pytest.mark.parametrize("content", [None, "{", '{"type": "Feature"}'])
def test_unreadable_file(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "places.geojson"
    if content is not None:
        path.write_text(content)
    with pytest.raises(PlaceSourceError):
        GeoJsonPlaces(path).places()
