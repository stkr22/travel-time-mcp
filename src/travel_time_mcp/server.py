"""The MCP server: tools, bearer-token auth and the ASGI app."""

import contextlib
import hmac
import logging
from collections.abc import AsyncGenerator

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from travel_time_mcp.config import Settings

log = logging.getLogger(__name__)

INSTRUCTIONS = "Answers travel time questions."

EXEMPT_PATHS = frozenset({"/healthz"})


class BearerAuth:
    """Reject requests without the static bearer token; the health endpoint stays open for probes."""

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


def build_mcp() -> MCPServer:
    """Create the MCP server. Register tools here with ``@mcp.tool()``."""
    return MCPServer("travel-time", instructions=INSTRUCTIONS)


def create_app(settings: Settings) -> Starlette:
    """Build the ASGI app."""
    mcp = build_mcp()
    mcp_app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Clients reach this through cluster DNS names; the bearer token and the network
        # policy are the boundary, not the Host header.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:
        async with mcp.session_manager.run():
            yield

    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/healthz", healthz), Mount("/", app=mcp_app)], lifespan=lifespan)
    if settings.mcp_token is not None:
        app.add_middleware(BearerAuth, token=settings.mcp_token.get_secret_value())
    else:
        log.warning("TRAVEL_TIME_MCP_TOKEN is unset: the MCP endpoint is unauthenticated")
    return app
