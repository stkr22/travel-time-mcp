import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from starlette.testclient import TestClient

from tests.conftest import JUNGFERNSTIEG, FakeTransitous, place
from travel_time_mcp.config import Settings
from travel_time_mcp.server import create_app


def initialize(client: TestClient, token: str | None = "secret") -> httpx2.Response:
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
    return client.post(
        "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
    )


def call(client: TestClient, tool: str, **arguments: object) -> dict[str, Any]:
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer secret"}
    params = {"name": tool, "arguments": arguments}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    resp = client.post("/mcp", headers=headers, json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


@pytest.fixture
def client(tmp_path: Path, fake: FakeTransitous) -> Iterator[TestClient]:
    places = tmp_path / "places.geojson"
    features = [
        {"type": "Feature", "id": id, "geometry": {"type": "Point", "coordinates": [p.lon, p.lat]}}
        for id, p in (("near", place("near", east_m=400)), ("far", place("far", east_m=90_000)))
    ]
    places.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    settings = Settings(mcp_token="secret", database_path=tmp_path / "db.sqlite3", places_file=places)
    with TestClient(create_app(settings, httpx2.MockTransport(fake))) as c:
        yield c


def test_initialize(client: TestClient) -> None:
    resp = initialize(client)
    assert resp.status_code == 200, resp.text
    assert resp.json()["result"]["serverInfo"]["name"] == "travel-time"


@pytest.mark.parametrize("token", [None, "wrong"])
def test_auth_required(client: TestClient, token: str | None) -> None:
    assert initialize(client, token=token).status_code == 401


def test_health_needs_no_token(client: TestClient) -> None:
    assert client.get("/healthz").text == "ok"


def test_no_token_configured_disables_auth(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("TRAVEL_TIME_MCP_TOKEN", raising=False)
    with TestClient(create_app(Settings(database_path=tmp_path / "db.sqlite3"))) as c:
        assert initialize(c, token=None).status_code == 200


ORIGIN = JUNGFERNSTIEG.model_dump()


def test_travel_times(client: TestClient) -> None:
    destinations = [place("a", east_m=800).model_dump(exclude={"name"})]
    result = call(client, "travel_times", origin=ORIGIN, mode="walk", max_minutes=30, destinations=destinations)
    answer = result["structuredContent"]
    assert [(r["id"], r["minutes"], r["basis"]) for r in answer["results"]] == [("a", 10, "fresh")]
    assert "https://transitous.org/sources/" in answer["attribution"]


def test_travel_times_rejects_too_many_destinations(client: TestClient) -> None:
    destinations = [{"id": str(n), "lat": 53.5, "lon": 10} for n in range(501)]
    result = call(client, "travel_times", origin=ORIGIN, mode="walk", max_minutes=30, destinations=destinations)
    assert result["isError"]


def test_limit_error_reaches_the_agent(client: TestClient) -> None:
    result = call(client, "reachable_places", origin=ORIGIN, mode="transit", max_minutes=90)
    assert result["isError"]
    assert "between 1 and 60" in result["content"][0]["text"]


def test_reachable_places(client: TestClient) -> None:
    answer = call(client, "reachable_places", origin=ORIGIN, mode="transit", max_minutes=30)["structuredContent"]
    assert [r["id"] for r in answer["results"]] == ["near"]
    assert (answer["not_reachable_count"], answer["not_reachable"]) == (1, None)


def test_reachable_places_without_a_source(tmp_path: Path) -> None:
    settings = Settings(mcp_token="secret", database_path=tmp_path / "db.sqlite3")
    with TestClient(create_app(settings)) as c:
        result = call(c, "reachable_places", origin=ORIGIN, mode="walk", max_minutes=30)
    assert "No places are configured" in result["content"][0]["text"]


def test_cache_status_and_metrics(client: TestClient) -> None:
    call(client, "reachable_places", origin=ORIGIN, mode="transit", max_minutes=30)
    assert call(client, "cache_status")["structuredContent"]["requests_last_24h"] == 4
    metrics = client.get("/metrics").text
    assert 'travel_time_questions_total{mode="transit",result="miss"} 1.0' in metrics
    assert 'travel_time_transitous_requests_total{endpoint="one-to-all",outcome="ok"} 4.0' in metrics
