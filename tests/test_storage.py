from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from travel_time_mcp import cli
from travel_time_mcp.config import Settings
from travel_time_mcp.models import Mode
from travel_time_mcp.storage import Stop, Storage, StorageError, require_rtree


def test_starts_with_an_empty_volume_and_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "db.sqlite3"
    storage = Storage(path)
    search = storage.save_transit_search(53.5, 10.0, "night", [Stop("a", 53.5, 10.0, 12.5)], 0, 100)
    storage.close()
    storage = Storage(path)
    assert list(storage.reachable_stops(search).values()) == [12.5]
    assert storage.search_count(50) == 1
    storage.close()


def test_moved_stop_is_found_at_its_new_place_only(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "db.sqlite3")
    for lat in (53.5, 53.6):
        storage.save_transit_search(53.5, 10.0, "night", [Stop("a", lat, 10.0, 5)], 0, 100)
    assert storage.stops_near(53.5, 10.0, 800) == []
    assert len(storage.stops_near(53.6, 10.0, 800)) == 1
    storage.close()


def test_expired_searches_are_deleted_with_their_times(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "db.sqlite3")
    storage.save_street_times(53.5, 10.0, Mode.WALK, {(1, 2): 3.0}, 0, 100)
    old = storage.searches_near(53.5, 10.0, Mode.WALK, "", 10, 50)[0].id
    storage.save_street_times(54.5, 10.0, Mode.WALK, {(3, 4): 3.0}, 200, 300)
    assert storage.search_count(0) == 1
    assert (1, 2) not in storage.street_times(old)
    storage.close()


def test_missing_rtree_has_a_clear_message() -> None:
    without = SimpleNamespace(execute=lambda _: SimpleNamespace(fetchone=lambda: None))
    with pytest.raises(StorageError, match="without the R\\*Tree module"):
        require_rtree(cast("Any", without))


def test_unusable_database_stops_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "db.sqlite3"
    path.write_text("this is not a database, but it is long enough to look like a broken header" * 20)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(database_path=path))
    with pytest.raises(SystemExit, match="Cannot use the database"):
        cli.main()
