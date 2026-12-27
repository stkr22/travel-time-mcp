"""Time cached answers for 500 destinations; the target is 200 ms on the target hardware.

Needs only the installed package and sends no requests, so it can run in a deployed pod:
    kubectl exec -i deploy/travel-time-mcp -- python - < benchmarks/cached_lookup.py
"""

import asyncio
import random
import statistics
import tempfile
import time
from pathlib import Path

from travel_time_mcp.config import Settings
from travel_time_mcp.metrics import Metrics
from travel_time_mcp.models import Destination, Mode, Point
from travel_time_mcp.service import TravelTimeService
from travel_time_mcp.storage import Stop, Storage
from travel_time_mcp.transitous import Transitous

ORIGIN = Point(lat=53.5534, lon=9.9925)
STOPS = 5_900
ROUNDS = 50


async def main() -> None:
    """Fill a temporary database and measure."""
    rng = random.Random(0)  # noqa: S311 - reproducible test data
    with tempfile.TemporaryDirectory() as directory:
        # A budget of zero proves that nothing is sent.
        settings = Settings(database_path=Path(directory) / "db.sqlite3", request_budget=0)
        storage, metrics = Storage(settings.database_path), Metrics()
        service = TravelTimeService(settings, storage, Transitous(settings, storage, metrics), metrics)
        # Denser towards the center, like a real city.
        stops = [
            Stop(str(n), rng.gauss(ORIGIN.lat, 0.06), rng.gauss(ORIGIN.lon, 0.1), rng.randint(5, 60))
            for n in range(STOPS)
        ]
        now = time.time()
        for slot in ("weekday_day", "weekday_evening", "night", "saturday", "sunday"):
            storage.save_transit_search(ORIGIN.lat, ORIGIN.lon, slot, stops, now, now + 3600)
        destinations = [
            Destination(id=str(n), lat=rng.gauss(ORIGIN.lat, 0.03), lon=rng.gauss(ORIGIN.lon, 0.05)) for n in range(500)
        ]
        times = []
        for _ in range(ROUNDS):
            started = time.perf_counter()
            await service.travel_times(ORIGIN, Mode.TRANSIT, 60, destinations)
            times.append((time.perf_counter() - started) * 1000)
        hits, questions = storage.question_counts()
        storage.close()
    if hits != questions:
        raise SystemExit("Not every answer came from the cache; the times below would mean nothing.")
    print(f"median {statistics.median(times):.0f} ms, slowest {max(times):.0f} ms")


asyncio.run(main())
