from collections.abc import Iterator

import httpx2
import pytest
from starlette.testclient import TestClient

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


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(Settings(mcp_token="secret"))) as c:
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


def test_no_token_configured_disables_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRAVEL_TIME_MCP_TOKEN", raising=False)
    with TestClient(create_app(Settings())) as c:
        assert initialize(c, token=None).status_code == 200
