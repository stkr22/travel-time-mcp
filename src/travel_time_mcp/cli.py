"""Command line entry point: runs the MCP server."""

import logging

import uvicorn

from travel_time_mcp.config import get_settings
from travel_time_mcp.server import create_app


def main() -> None:
    """Serve until stopped."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None, proxy_headers=False)
