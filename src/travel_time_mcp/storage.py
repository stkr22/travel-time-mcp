"""SQLite storage for searches, stops and street times.

Everything here can be fetched again, so the file needs no backup.
"""

import sqlite3
import zlib
from array import array
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from pathlib import Path

from travel_time_mcp.geo import bounding_box, distance_m
from travel_time_mcp.models import Mode

DAY_SECONDS = 86_400
SAME_ORIGIN_M = 1.0
_IDS_PER_QUERY = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    mode TEXT NOT NULL,
    slot TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    reachable BLOB
);
CREATE INDEX IF NOT EXISTS searches_expiry ON searches (expires_at);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING rtree (id, min_lat, max_lat, min_lon, max_lon);
CREATE TABLE IF NOT EXISTS stops (id INTEGER PRIMARY KEY, stop_id TEXT NOT NULL UNIQUE, lat REAL NOT NULL,
    lon REAL NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS stop_index USING rtree (id, min_lat, max_lat, min_lon, max_lon);
CREATE TABLE IF NOT EXISTS street_times (
    search_id INTEGER NOT NULL REFERENCES searches (id) ON DELETE CASCADE,
    lat INTEGER NOT NULL,
    lon INTEGER NOT NULL,
    seconds REAL,
    PRIMARY KEY (search_id, lat, lon)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS requests (sent_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS requests_sent_at ON requests (sent_at);
CREATE TABLE IF NOT EXISTS questions (hit INTEGER PRIMARY KEY, count INTEGER NOT NULL);
"""

# Overlap instead of containment, because the index rounds coordinates outwards.
_SEARCHES_NEAR = """
SELECT s.id, s.lat, s.lon, s.fetched_at FROM search_index i JOIN searches s ON s.id = i.id
WHERE i.max_lat >= ? AND i.min_lat <= ? AND i.max_lon >= ? AND i.min_lon <= ?
AND s.mode = ? AND s.slot = ? AND s.expires_at > ?
"""
_STOPS_NEAR = """
SELECT i.id, i.min_lat, i.min_lon FROM stop_index i
WHERE i.max_lat >= ? AND i.min_lat <= ? AND i.max_lon >= ? AND i.min_lon <= ?
"""

type Coordinate = tuple[int, int]
"""A destination in units of 1e-5 degrees, about a meter, so that float noise does not cause a new request."""


class StorageError(Exception):
    """The database cannot be used."""


@dataclass(frozen=True)
class StoredSearch:
    """An earlier search and how far its origin is from the current one."""

    id: int
    offset_m: float


@dataclass(frozen=True)
class Stop:
    """A public transport stop with the minutes it takes to get there."""

    stop_id: str
    lat: float
    lon: float
    minutes: float


def coordinate(lat: float, lon: float) -> Coordinate:
    """Return the storage key of a destination."""
    return round(lat * 1e5), round(lon * 1e5)


def require_rtree(conn: sqlite3.Connection) -> None:
    """Fail early and clearly: SQLite's own message would only name a missing module."""
    if conn.execute("SELECT 1 FROM pragma_module_list WHERE name = 'rtree'").fetchone() is None:
        raise StorageError(
            f"SQLite {sqlite3.sqlite_version} was built without the R*Tree module, which travel-time-mcp needs. "
            "Use a Python whose SQLite is compiled with SQLITE_ENABLE_RTREE."
        )


class Storage:
    """All reads and writes. Keep SQL inside this class so that PostGIS stays possible."""

    def __init__(self, path: Path) -> None:
        """Open the database, creating it if needed."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Only the event loop uses the connection, but that may run in another thread than this.
            self._conn = sqlite3.connect(path, check_same_thread=False)
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"Cannot open the database {path}: {error}") from error
        try:
            require_rtree(self._conn)
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(_SCHEMA)
        except sqlite3.Error as error:
            self._conn.close()
            raise StorageError(f"Cannot use the database {path}: {error}") from error
        except StorageError:
            self._conn.close()
            raise

    def close(self) -> None:
        """Close the database."""
        self._conn.close()

    def searches_near(
        self, lat: float, lon: float, mode: Mode, slot: str, radius_m: float, now: float
    ) -> list[StoredSearch]:
        """Return unexpired searches within the radius, closest first and newest first among equals."""
        rows = self._conn.execute(_SEARCHES_NEAR, (*bounding_box(lat, lon, radius_m), mode.value, slot, now))
        found = [(distance_m(lat, lon, row[1], row[2]), -row[3], row[0]) for row in rows]
        return [StoredSearch(id, offset) for offset, _, id in sorted(found) if offset <= radius_m]

    def save_transit_search(
        self, lat: float, lon: float, slot: str, stops: Sequence[Stop], now: float, expires_at: float
    ) -> int:
        """Store a public transport search with every stop it reached."""
        with self._conn:
            self._delete_expired(now)
            ids = self._save_stops(stops)
            # Half minutes, because the median of an even number of departures can fall between two.
            halves = array("B", (round(stop.minutes * 2) for stop in stops))
            blob = zlib.compress(array("I", ids).tobytes() + halves.tobytes())
            return self._insert_search(lat, lon, Mode.TRANSIT, slot, now, expires_at, blob)

    def reachable_stops(self, search_id: int) -> dict[int, float]:
        """Return minutes by internal stop id."""
        (blob,) = self._conn.execute("SELECT reachable FROM searches WHERE id = ?", (search_id,)).fetchone()
        raw = zlib.decompress(blob)
        ids, halves = array("I"), array("B")
        count = len(raw) // (ids.itemsize + halves.itemsize)
        ids.frombytes(raw[: count * ids.itemsize])
        halves.frombytes(raw[count * ids.itemsize :])
        return {stop: half / 2 for stop, half in zip(ids, halves, strict=True)}

    def stops_near(self, lat: float, lon: float, radius_m: float) -> list[tuple[int, float, float]]:
        """Return (internal id, lat, lon) of stops in the box around the circle.

        Reads the index alone: its 32-bit coordinates are off by less than a meter, and skipping the
        join is what keeps 500 destinations fast.
        """
        return self._conn.execute(_STOPS_NEAR, bounding_box(lat, lon, radius_m)).fetchall()

    def save_street_times(
        self,
        lat: float,
        lon: float,
        mode: Mode,
        times: Mapping[Coordinate, float | None],
        now: float,
        expires_at: float,
    ) -> None:
        """Store seconds per destination; None means not reachable within the search limit."""
        with self._conn:
            self._delete_expired(now)
            existing = self.searches_near(lat, lon, mode, "", SAME_ORIGIN_M, now)
            search_id = existing[0].id if existing else self._insert_search(lat, lon, mode, "", now, expires_at, None)
            self._conn.executemany(
                "INSERT OR REPLACE INTO street_times VALUES (?, ?, ?, ?)",
                ((search_id, *key, seconds) for key, seconds in times.items()),
            )

    def street_times(self, search_id: int) -> dict[Coordinate, float | None]:
        """Return the stored seconds per destination of one search."""
        rows = self._conn.execute("SELECT lat, lon, seconds FROM street_times WHERE search_id = ?", (search_id,))
        return {(lat, lon): seconds for lat, lon, seconds in rows}

    def record_request(self, now: float) -> None:
        """Count a request against the budget. Stored, so that a restart does not reset the budget."""
        with self._conn:
            self._conn.execute("DELETE FROM requests WHERE sent_at <= ?", (now - DAY_SECONDS,))
            self._conn.execute("INSERT INTO requests VALUES (?)", (now,))

    def requests_last_day(self, now: float) -> int:
        """Return the number of requests in the last 24 hours."""
        query = "SELECT count(*) FROM requests WHERE sent_at > ?"
        return self._conn.execute(query, (now - DAY_SECONDS,)).fetchone()[0]

    def count_question(self, *, hit: bool) -> None:
        """Remember whether a question was answered without a request."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO questions VALUES (?, 1) ON CONFLICT (hit) DO UPDATE SET count = count + 1", (int(hit),)
            )

    def question_counts(self) -> tuple[int, int]:
        """Return (hits, all questions)."""
        counts = dict(self._conn.execute("SELECT hit, count FROM questions").fetchall())
        return counts.get(1, 0), sum(counts.values())

    def search_count(self, now: float) -> int:
        """Return the number of unexpired searches."""
        return self._conn.execute("SELECT count(*) FROM searches WHERE expires_at > ?", (now,)).fetchone()[0]

    def _insert_search(
        self, lat: float, lon: float, mode: Mode, slot: str, now: float, expires_at: float, reachable: bytes | None
    ) -> int:
        row = self._conn.execute(
            "INSERT INTO searches (lat, lon, mode, slot, fetched_at, expires_at, reachable) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (lat, lon, mode.value, slot, now, expires_at, reachable),
        ).fetchone()
        self._conn.execute("INSERT INTO search_index VALUES (?, ?, ?, ?, ?)", (row[0], lat, lat, lon, lon))
        return row[0]

    def _save_stops(self, stops: Sequence[Stop]) -> list[int]:
        self._conn.executemany(
            "INSERT INTO stops (stop_id, lat, lon) VALUES (?, ?, ?) "
            "ON CONFLICT (stop_id) DO UPDATE SET lat = excluded.lat, lon = excluded.lon",
            ((stop.stop_id, stop.lat, stop.lon) for stop in stops),
        )
        ids: dict[str, int] = {}
        for batch in batched((stop.stop_id for stop in stops), _IDS_PER_QUERY, strict=False):
            marks = ",".join("?" * len(batch))
            query = f"SELECT stop_id, id FROM stops WHERE stop_id IN ({marks})"  # noqa: S608 - placeholders only
            ids.update(self._conn.execute(query, batch).fetchall())
        self._conn.executemany(
            "INSERT OR REPLACE INTO stop_index VALUES (?, ?, ?, ?, ?)",
            self._index_rows((ids[stop.stop_id], stop) for stop in stops),
        )
        return [ids[stop.stop_id] for stop in stops]

    @staticmethod
    def _index_rows(stops: Iterable[tuple[int, Stop]]) -> Iterable[tuple[int, float, float, float, float]]:
        return ((id, stop.lat, stop.lat, stop.lon, stop.lon) for id, stop in stops)

    def _delete_expired(self, now: float) -> None:
        self._conn.execute(
            "DELETE FROM search_index WHERE id IN (SELECT id FROM searches WHERE expires_at <= ?)", (now,)
        )
        self._conn.execute("DELETE FROM searches WHERE expires_at <= ?", (now,))
