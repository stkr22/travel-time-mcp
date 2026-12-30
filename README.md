# travel-time-mcp

An MCP server (streamable HTTP) that answers "which of these places can I reach within 30 minutes by public transport, on
foot, by bike or by car?" for all places at once. Times come from [Transitous](https://transitous.org). Every search is
stored in SQLite, and later questions from within 250 m reuse it.

## Tools

| Tool | Answers |
|---|---|
| `travel_times` | Minutes from an origin to up to 500 destinations |
| `reachable_places` | The same for all places in the configured GeoJSON file, so that no coordinates pass through the chat |
| `cache_status` | Stored searches, hit rate, requests to Transitous in the last 24 hours |

Each result has a `basis`:

- `fresh`: routed for this question.
- `nearby_search`: reused from an earlier search, `search_offset_m` away. In a test, 90% of times were off by
  5 minutes or less, so results up to 5 minutes over the limit are included and marked `borderline`.
- `straight_line`: a rough guess from the distance. Used only if routing gave no answer: Transitous is down, the request
  budget is used up, or the place could not be matched to a street.

## How it works

- **Public transport:** one search stores every stop reachable within 60 minutes, so places added later need no request.
  The last walk (up to 800 m) is added per destination. Each search combines four departures 5 minutes apart. Searches are
  kept per time slot: weekday day, weekday evening, night, Saturday, Sunday.
- **Walk, bike, car:** times are stored per destination, and only missing ones are requested. The time of day is ignored.
- **Departure dates** are moved to the same weekday and time in the coming week, because timetables cover a limited period.
- **Public holidays** are not recognized. A search made on one is stored under its normal weekday until it expires.

## Rules for Transitous

Its [usage policy](https://transitous.org/api/) asks for open source, non-commercial use, a contact in the User-Agent and
visible attribution (part of every answer). Ask in its Matrix channel before going above roughly 720 requests a day.
Requests are sent one at a time, because it rejects bursts.

## Configuration

| Variable | Default | |
|---|---|---|
| `TRAVEL_TIME_MCP_TOKEN` | unset | Static bearer token. If unset, the server runs unauthenticated (development only). |
| `TRAVEL_TIME_HOST` | `0.0.0.0` | |
| `TRAVEL_TIME_PORT` | `8000` | MCP at `/mcp`; without token: health check at `/healthz`, Prometheus metrics at `/metrics` |
| `TRAVEL_TIME_DATABASE_PATH` | `travel-time.sqlite3`, in the image `/data/travel-time.sqlite3` | Can be fetched again, so it needs no backup |
| `TRAVEL_TIME_PLACES_FILE` | unset | GeoJSON `FeatureCollection` of points for `reachable_places`; reread when it changes |
| `TRAVEL_TIME_CONTACT` | this repository | Email address or website sent to Transitous |
| `TRAVEL_TIME_REQUEST_BUDGET` | `500` | Requests in any 24 hours; a new public transport search costs four |
| `TRAVEL_TIME_REUSE_RADIUS_M` | `250` | |
| `TRAVEL_TIME_TRANSIT_EXPIRY_DAYS` | `21` | |
| `TRAVEL_TIME_STREET_EXPIRY_DAYS` | `182` | |
| `TRAVEL_TIME_TIMEZONE` | `Europe/Berlin` | For time slots and departure times without an offset |

The remaining settings (slot hours, walking speed, rough speeds, limits) are in
[config.py](src/travel_time_mcp/config.py).

## Deployment

The image runs as user and group 1001, which must be able to write to `/data` (`fsGroup: 1001` in Kubernetes). Run a
single replica with the `Recreate` strategy, because the database belongs to one process. The only outgoing connections
are DNS and HTTPS to `api.transitous.org`.

To check the speed on the target hardware (cached answers for 500 destinations should take less than 200 ms):

```bash
kubectl exec -i deploy/travel-time-mcp -- python - < benchmarks/cached_lookup.py
```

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

The release PR runs only the lockfile check and the container build (`scope` in `.github/workflows/ci.yml`), because
the code on `main` already passed the full CI. This relies on the ruleset for `main`: changes only through a PR that is
up to date, with `ci-ok` as the required check.
