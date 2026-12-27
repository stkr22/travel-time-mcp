"""Command line entry point: runs the MCP server."""

import logging

import uvicorn

from travel_time_mcp.config import get_settings
from travel_time_mcp.server import create_app
from travel_time_mcp.storage import StorageError


def main() -> None:
    """Serve until stopped."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    try:
        app = create_app(settings)
    except StorageError as error:
        raise SystemExit(f"travel-time-mcp: {error}") from error
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None, proxy_headers=False)
