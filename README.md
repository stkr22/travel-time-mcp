# travel-time-mcp

An MCP server (streamable HTTP) that answers travel time questions. The server skeleton is in place; it has no tools yet.

## Configuration

| Variable | Default | |
|---|---|---|
| `TRAVEL_TIME_MCP_TOKEN` | unset | Static bearer token. If unset, the server runs unauthenticated (development only). |
| `TRAVEL_TIME_HOST` | `0.0.0.0` | |
| `TRAVEL_TIME_PORT` | `8000` | MCP at `/mcp`, health check at `/healthz` |

## Development

Open the repository in the dev container, or use a local uv that satisfies `required-version` in `pyproject.toml`.

```bash
uv sync --group dev
uv tool run prek install                    # git hooks
cp .env.example .env
uv run --env-file .env travel-time-mcp      # http://localhost:8000/mcp
uv run pytest
```

## Releases

release-please opens a release PR from the conventional commits on `main`. Merging it creates the GitHub release, which
publishes `ghcr.io/stkr22/travel-time-mcp`. The repository needs the secrets `APP_ID` and `APP_PRIVATE_KEY`.
