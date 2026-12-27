"""The MCP server: tools, bearer-token auth and the ASGI app."""

import contextlib
import hmac
import logging
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Annotated

import httpx2
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from travel_time_mcp.config import Settings
from travel_time_mcp.metrics import Metrics
from travel_time_mcp.models import CacheStatus, Destination, Mode, Point, TravelTimes
from travel_time_mcp.places import GeoJsonPlaces, PlaceSource, PlaceSourceError
from travel_time_mcp.service import QuestionError, TravelTimeService
from travel_time_mcp.storage import Storage
from travel_time_mcp.transitous import Transitous

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
Answers which places can be reached within a time limit by public transport, on foot, by bike or by car.
Ask about all candidate places in one call instead of one call per place.
"""

EXEMPT_PATHS = frozenset({"/healthz", "/metrics"})

MaxMinutes = Annotated[int, Field(ge=1, description="Time limit. At most 60 for transit, 120 for the other modes.")]
TravelMode = Annotated[Mode, Field(description="transit covers bus, train and ferry, including the walks.")]
Departure = Annotated[
    datetime | None,
    Field(description="ISO 8601; local time if it has no offset. Default: now. Only matters for transit."),
]


class BearerAuth:
    """Reject requests without the static bearer token; health and metrics stay open for probes and scrapers."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        """Wrap ``app``."""
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the Authorization header in constant time."""
        if scope["type"] != "http" or scope["path"] in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        supplied = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(supplied, self.expected):
            response = JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_mcp(service: TravelTimeService, source: PlaceSource | None) -> MCPServer:
    """Create the MCP server. Register tools here with ``@mcp.tool()``."""
    mcp = MCPServer("travel-time", instructions=INSTRUCTIONS)

    @mcp.tool()
    async def travel_times(
        origin: Point,
        mode: TravelMode,
        max_minutes: MaxMinutes,
        destinations: Annotated[list[Destination], Field(min_length=1, max_length=500)],
        departure: Departure = None,
    ) -> TravelTimes:
        """Travel times from one origin to up to 500 destinations at once, limited to those within max_minutes."""
        try:
            return await service.travel_times(origin, mode, max_minutes, destinations, departure)
        except QuestionError as error:
            raise ToolError(str(error)) from error

    @mcp.tool()
    async def reachable_places(
        origin: Point, mode: TravelMode, max_minutes: MaxMinutes, departure: Departure = None
    ) -> TravelTimes:
        """Which of the user's saved places are within max_minutes. No coordinates of the places needed."""
        if source is None:
            raise ToolError("No places are configured on this server. Use travel_times with your own destinations.")
        try:
            answer = await service.travel_times(origin, mode, max_minutes, source.places(), departure)
        except (QuestionError, PlaceSourceError) as error:
            raise ToolError(str(error)) from error
        return answer.model_copy(update={"not_reachable": None})

    @mcp.tool()
    async def cache_status() -> CacheStatus:
        """Report the number of stored searches, the hit rate and the requests to Transitous in the last 24 hours."""
        return service.cache_status()

    return mcp


def create_app(settings: Settings, transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """Build the ASGI app. ``transport`` replaces the network in tests."""
    storage = Storage(settings.database_path)
    metrics = Metrics()
    transitous = Transitous(settings, storage, metrics, transport=transport)
    service = TravelTimeService(settings, storage, transitous, metrics)
    mcp = build_mcp(service, GeoJsonPlaces(settings.places_file) if settings.places_file else None)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Clients reach this through cluster DNS names; the bearer token and the network
        # policy are the boundary, not the Host header.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await transitous.aclose()
            storage.close()

    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    async def metrics_endpoint(_: Request) -> Response:
        return Response(generate_latest(metrics.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    routes = [Route("/healthz", healthz), Route("/metrics", metrics_endpoint), Mount("/", app=mcp_app)]
    app = Starlette(routes=routes, lifespan=lifespan)
    if settings.mcp_token is not None:
        app.add_middleware(BearerAuth, token=settings.mcp_token.get_secret_value())
    else:
        log.warning("TRAVEL_TIME_MCP_TOKEN is unset: the MCP endpoint is unauthenticated")
    return app
