import asyncio
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import parse_qs

import httpx2
import pytest

from tests.conftest import BERLIN, JUNGFERNSTIEG, FakeTransitous, Harness, moved, place
from travel_time_mcp.models import Basis, Mode
from travel_time_mcp.service import CAR_NOTE, QuestionError

DAY = 86_400


def bus_to(fake: FakeTransitous, east_m: float, *minutes: float | None, id: str = "bus") -> None:
    fake.stops[id] = (moved(JUNGFERNSTIEG, east_m=east_m), list(minutes))


async def test_every_place_gets_minutes_in_one_call(harness: Harness) -> None:
    bus_to(harness.transitous, 2000, 10)
    places = [place("near", north_m=300), place("at_stop", east_m=2000), place("past_stop", east_m=2300)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, places)
    assert [(r.id, r.minutes) for r in answer.results] == [("near", 5), ("at_stop", 10), ("past_stop", 15)]
    assert {r.basis for r in answer.results} == {Basis.FRESH}


async def test_place_with_direct_bus_is_found_although_walking_takes_too_long(harness: Harness) -> None:
    bus_to(harness.transitous, 2000, 10)
    far = [place("a", east_m=2050)]
    assert (await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, far)).results[0].minutes == 11
    assert (await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 20, far)).not_reachable == ["a"]


async def test_last_walk_is_limited(harness: Harness) -> None:
    bus_to(harness.transitous, 5000, 10)
    places = [place("in", east_m=5790), place("out", east_m=5810)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 40, places)
    assert [r.id for r in answer.results] == ["in"]


@pytest.mark.parametrize("mode", list(Mode))
async def test_reuse_from_200_m_but_not_from_300_m(harness: Harness, mode: Mode) -> None:
    places = [place("a", east_m=800)]
    await harness.service.travel_times(JUNGFERNSTIEG, mode, 30, places)
    sent = len(harness.transitous.requests)

    answer = await harness.service.travel_times(moved(JUNGFERNSTIEG, north_m=200), mode, 30, places)
    assert len(harness.transitous.requests) == sent
    assert answer.results[0].basis is Basis.NEARBY_SEARCH
    assert answer.results[0].search_offset_m == 200

    answer = await harness.service.travel_times(moved(JUNGFERNSTIEG, north_m=-300), mode, 30, places)
    assert len(harness.transitous.requests) > sent
    assert answer.results[0].basis is Basis.FRESH


async def test_closest_search_wins(harness: Harness) -> None:
    for offset in (-240, 100):
        await harness.service.travel_times(moved(JUNGFERNSTIEG, north_m=offset), Mode.WALK, 30, [place("a")])
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [place("a")])
    assert answer.results[0].search_offset_m == 100


async def test_time_slots_matter_for_transit_only(harness: Harness) -> None:
    places = [place("a", east_m=800)]
    noon = datetime(2026, 12, 30, 12, 0)
    for mode, extra in ((Mode.TRANSIT, 4), (Mode.WALK, 0)):
        await harness.service.travel_times(JUNGFERNSTIEG, mode, 30, places)
        sent = len(harness.transitous.requests)
        await harness.service.travel_times(JUNGFERNSTIEG, mode, 30, places, noon)
        assert len(harness.transitous.requests) - sent == extra


@pytest.mark.parametrize(
    ("day", "hour", "slot"),
    [
        (29, 6, "weekday_day"),
        (29, 17, "weekday_day"),
        (29, 18, "weekday_evening"),
        (29, 23, "night"),
        (26, 5, "night"),
        (26, 12, "saturday"),
        (27, 22, "sunday"),
    ],
)
def test_time_slot(harness: Harness, day: int, hour: int, slot: str) -> None:
    assert harness.service.time_slot(datetime(2026, 12, day, hour, tzinfo=BERLIN)) == slot


async def test_transit_requests(harness: Harness) -> None:
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")])
    queries = [parse_qs(r.url.query.decode()) for r in harness.transitous.requests]
    assert [q["time"] for q in queries] == [[f"2026-12-29T18:{m:02}:00Z"] for m in (0, 5, 10, 15)]
    assert {q["realtimeMode"][0] for q in queries} == {"OFF"}
    assert {q["maxTravelTime"][0] for q in queries} == {"60"}
    agent = harness.transitous.requests[0].headers["user-agent"]
    assert agent.startswith("travel-time-mcp/")
    assert "https://github.com/stkr22/travel-time-mcp" in agent


@pytest.mark.parametrize("weeks", [-2, 1, 30])
async def test_departure_moves_into_the_coming_week(harness: Harness, weeks: int) -> None:
    departure = datetime(2026, 12, 30, 19, 0, tzinfo=BERLIN) + timedelta(weeks=weeks)
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")], departure)
    assert harness.transitous.requests[0].url.params["time"] == "2026-12-30T18:00:00Z"


async def test_median_of_departures(harness: Harness) -> None:
    bus_to(harness.transitous, 3000, 10, 12, 20, 40, id="median")
    bus_to(harness.transitous, 6000, 10, 12, 20, None, id="three_of_four")
    bus_to(harness.transitous, 9000, 10, 12, None, None, id="two_of_four")
    places = [place("median", east_m=3000), place("three", east_m=6000), place("two", east_m=9000)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 60, places)
    assert [(r.id, r.minutes) for r in answer.results] == [("median", 16), ("three", 16)]
    assert answer.not_reachable == ["two"]


async def test_new_place_needs_no_request_after_transit_search(harness: Harness) -> None:
    bus_to(harness.transitous, 4000, 15)
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("old")])
    sent = len(harness.transitous.requests)
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("new", east_m=4000)])
    assert answer.results[0].minutes == 15
    assert len(harness.transitous.requests) == sent


async def test_street_requests_only_missing_destinations(harness: Harness) -> None:
    old, new = place("old", east_m=400), place("new", east_m=800)
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [old])
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [old, new])
    assert harness.transitous.requests[-1].content.count(b";") == 2  # the origin and one destination
    assert [r.basis for r in answer.results] == [Basis.NEARBY_SEARCH, Basis.FRESH]
    assert harness.service.cache_status().searches == 1


async def test_street_destinations_are_batched(harness: Harness) -> None:
    places = [place(str(n), north_m=n) for n in range(0, 1500, 3)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, places)
    assert len(answer.results) == 500
    assert len(harness.transitous.requests) == 4


async def test_street_places_beyond_any_speed_cost_no_request(harness: Harness) -> None:
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [place("far", east_m=20_000)])
    assert answer.not_reachable == ["far"]
    assert harness.transitous.requests == []


async def test_reused_result_slightly_over_the_limit_is_borderline(harness: Harness) -> None:
    bus_to(harness.transitous, 5000, 33)
    bus_to(harness.transitous, 9000, 36, id="later")
    places = [place("33", east_m=5000), place("36", east_m=9000)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, places)
    assert answer.not_reachable == ["33", "36"]
    answer = await harness.service.travel_times(moved(JUNGFERNSTIEG, north_m=100), Mode.TRANSIT, 30, places)
    assert [(r.id, r.borderline) for r in answer.results] == [("33", True)]


@pytest.mark.parametrize("mode", list(Mode))
async def test_unreachable_transitous_gives_rough_times_for_plausible_places(harness: Harness, mode: Mode) -> None:
    harness.transitous.down = True
    # Far enough to be implausible, close enough that a street request is still tried.
    places = [place("near", east_m=500), place("far", east_m=150_000 if mode is Mode.TRANSIT else 3800)]
    limit = {Mode.WALK: 30, Mode.BIKE: 10, Mode.CAR: 5, Mode.TRANSIT: 30}[mode]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, mode, limit, places)
    assert [(r.id, r.basis) for r in answer.results] == [("near", Basis.STRAIGHT_LINE)]
    assert answer.unknown == ["far"]
    assert answer.not_reachable == []
    assert "could not be reached" in answer.notes[-1]


async def test_outage_pauses_requests(harness: Harness) -> None:
    harness.transitous.status = 503
    for _ in range(3):
        await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [place("a")])
    assert len(harness.transitous.requests) == 1
    harness.transitous.status = 200
    harness.now += 61
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [place("a")])
    assert answer.results[0].basis is Basis.FRESH


@pytest.mark.parametrize("mode", list(Mode))
async def test_simultaneous_questions_share_one_search(harness: Harness, mode: Mode) -> None:
    questions = [harness.service.travel_times(JUNGFERNSTIEG, mode, 30, [place("a", east_m=300)]) for _ in range(5)]
    answers = await asyncio.gather(*questions)
    assert sorted(a.results[0].basis for a in answers) == [Basis.FRESH] + [Basis.NEARBY_SEARCH] * 4
    assert len(harness.transitous.requests) == (4 if mode is Mode.TRANSIT else 1)


async def test_failed_search_costs_one_request(harness: Harness) -> None:
    harness.transitous.down = True
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")])
    assert harness.service.cache_status().requests_last_24h == 1


async def test_failed_search_is_not_stored(harness: Harness) -> None:
    harness.transitous.down = True
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")])
    assert harness.service.cache_status().searches == 0


async def test_place_off_the_street_network_gets_a_rough_time(harness: Harness) -> None:
    lost = place("lost", east_m=500)
    harness.transitous.unroutable.add(f"{lost.lat};{lost.lon}")
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, [lost])
    assert answer.results[0].basis is Basis.STRAIGHT_LINE
    assert "matched to a street" in answer.notes[0]


async def test_budget(make_harness: Callable[..., Harness]) -> None:
    harness = make_harness(request_budget=5)
    near = [place("a", east_m=500)]
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, near)

    # Four more do not fit: nothing is sent, but the cache and rough times still answer.
    elsewhere = moved(JUNGFERNSTIEG, north_m=1000)
    answer = await harness.service.travel_times(elsewhere, Mode.TRANSIT, 30, near)
    assert answer.results[0].basis is Basis.STRAIGHT_LINE
    assert "budget" in answer.notes[0]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, near)
    assert answer.results[0].basis is Basis.NEARBY_SEARCH
    assert len(harness.transitous.requests) == 4

    harness.now += DAY + 1
    answer = await harness.service.travel_times(elsewhere, Mode.TRANSIT, 30, near)
    assert answer.results[0].basis is Basis.FRESH


async def test_budget_running_out_between_batches_keeps_what_was_fetched(make_harness: Callable[..., Harness]) -> None:
    harness = make_harness(request_budget=1)
    places = [place(str(n), north_m=n * 5) for n in range(200)]
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.WALK, 30, places)
    bases = [r.basis for r in answer.results]
    assert (bases.count(Basis.FRESH), bases.count(Basis.STRAIGHT_LINE)) == (128, 72)


@pytest.mark.parametrize(("mode", "days"), [(Mode.TRANSIT, 21), (Mode.WALK, 182)])
async def test_expiry(harness: Harness, mode: Mode, days: int) -> None:
    basis = []
    for wait in (0, days * DAY - 1, 1):
        harness.now += wait
        departure = datetime.fromtimestamp(harness.now, BERLIN).replace(hour=12) + timedelta(days=1)
        while departure.weekday() > 4:
            departure += timedelta(days=1)
        answer = await harness.service.travel_times(JUNGFERNSTIEG, mode, 30, [place("a")], departure)
        basis.append(answer.results[0].basis)
    assert basis == [Basis.FRESH, Basis.NEARBY_SEARCH, Basis.FRESH]
    assert harness.service.cache_status().searches == 1


@pytest.mark.parametrize(("mode", "limit"), [(Mode.TRANSIT, 61), (Mode.WALK, 121), (Mode.WALK, 0)])
async def test_limit_out_of_range(harness: Harness, mode: Mode, limit: int) -> None:
    with pytest.raises(QuestionError, match="max_minutes"):
        await harness.service.travel_times(JUNGFERNSTIEG, mode, limit, [place("a")])


async def test_car_times_are_labelled_a_lower_bound(harness: Harness) -> None:
    assert CAR_NOTE in (await harness.service.travel_times(JUNGFERNSTIEG, Mode.CAR, 30, [place("a")])).notes


async def test_cache_status(harness: Harness) -> None:
    assert harness.service.cache_status().hit_rate is None
    for _ in range(4):
        await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")])
    status = harness.service.cache_status()
    assert (status.searches, status.questions, status.hit_rate, status.requests_last_24h) == (1, 4, 0.75, 4)


async def test_unexpected_answer_is_a_failure(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeTransitous, "_one_to_all", lambda _: httpx2.Response(200, json={"surprise": 1}))
    answer = await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 30, [place("a")])
    assert "unexpected format" in answer.notes[0]


async def test_cached_answer_for_500_destinations_is_fast(harness: Harness) -> None:
    # About as many stops as a real 60-minute search from Jungfernstieg, over 24 x 24 km.
    for n in range(5800):
        point = moved(JUNGFERNSTIEG, (n % 76 - 38) * 320, (n // 76 - 38) * 320)
        harness.transitous.stops[str(n)] = (point, [20 + n % 40])
    places = [place(str(n), north_m=(n % 25 - 12) * 700, east_m=(n // 25 - 10) * 700) for n in range(500)]
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 60, places)
    started = time.perf_counter()
    await harness.service.travel_times(JUNGFERNSTIEG, Mode.TRANSIT, 60, places)
    assert time.perf_counter() - started < 0.2
