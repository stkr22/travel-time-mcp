# AGENTS.md

## Project Structure

MCP server that answers travel time questions, over streamable HTTP (overview and configuration in README.md):

- `src/travel_time_mcp/server.py` – MCP server, bearer-token auth and the ASGI app; tools are registered in `build_mcp`
- `src/travel_time_mcp/service.py` – the logic behind the tools: reuse, last walk, fallback to straight-line guesses
- `src/travel_time_mcp/transitous.py` – Transitous client: request budget, pause after failures, one request at a time
- `src/travel_time_mcp/storage.py` – all SQL; SQLite with R\*Tree indexes
- `src/travel_time_mcp/places.py` – `PlaceSource` interface and the GeoJSON source
- `src/travel_time_mcp/models.py`, `geo.py`, `metrics.py` – tool types, distances, Prometheus metrics
- `src/travel_time_mcp/config.py` – settings from `TRAVEL_TIME_*` environment variables
- `src/travel_time_mcp/cli.py` – the `travel-time-mcp` command
- `tests/` – pytest suite; talks to the ASGI app through Starlette's test client and to a fake Transitous (`conftest.py`).
  Tests must not call the real one
- `benchmarks/` – scripts to run on the target hardware

The uv version is pinned in four places that must move together: `[tool.uv]` and `[build-system]` in `pyproject.toml`,
`Containerfile` and `.devcontainer/devcontainer.json`.

## Core Commands

Add a dependency
```bash
uv add 'httpx~=0.29'
```
Apply formatting, check code quality and validate types. Always run after the end of a task.
```bash
uv run ruff check --fix . && uv run ruff format . && uv run ty check
```
Always use uv for any python module/code
```bash
uv run pytest
```

## Development Guidelines

- **Code Documentation**: Document the *why*, not the *what*, and check whether documentation needs updating after medium to large changes.
- Validate all external inputs with pydantic or pydantic-settings
- All changes must be tested. If you're not testing your changes, you're not done.
- If **outdated** tests block your implementation suggest changing them.
- Follow existing code style. Check neighboring files for patterns.
- **Never commit to main**: work on a branch and open a pull request.
- **Clear commit messages**: Explain the *why*, use conventional commits, keep the message below 300 characters
