# ThorMCP-Hub Technical Architecture & Development Guide

> Technical architecture, security model, local development/testing workflows, and multi-arch Docker CI/CD documentation for **ThorMCP-Hub v0.1.1**.  
> Looking to deploy the container, configure Traefik/Authentik, or pair your handheld? See the **[End-User & Homelab Operator Guide](../README.md)**.  
> Developing the Android client/server app? See **[ThorMCP Technical Architecture](https://github.com/bboti86/ThorMCP/blob/main/docs/ARCHITECTURE.md)**.

---

## 1. System Overview

**ThorMCP-Hub** is a Python 3.12 ASGI server combining the official MCP Python SDK (`MCPServer`), Starlette routing, a pure ASGI Bearer authentication + CORS wrapper, thread-safe SQLite + FTS5 multi-device persistence, background handheld health/pull workers, and async `httpx` clients for handheld launch proxying, IGDB v4, and RomM.

```mermaid
flowchart TD
    Clients["AI Clients (Antigravity, Claude, Cursor, VS Code)"] -->|"HTTPS /mcp or /sse"| Proxy["Traefik v3 + Optional Authentik ForwardAuth"]
    Handhelds["Android Handhelds (ThorMCP v0.2.0+)"] -->|"POST /api/sync/push gzip"| Proxy
    Proxy -->|"Bypass on /mcp /sse /api/sync /api/devices /health"| Middleware["ThorHubAuthAndCorsMiddleware (Pure ASGI)"]
    Proxy -->|"ForwardAuth on /"| Middleware

    Middleware --> Routes["Starlette App (/, /health, /api/sync/*, /api/devices*)"]
    Middleware --> McpApp["MCPServer (Streamable HTTP /mcp + Legacy SSE /sse)"]

    McpApp --> Telemetry["TelemetryRecorder (50-entry Ring Buffer)"]
    McpApp --> DB["HubDatabase (SQLite + FTS5 + RLock + asyncio.to_thread)"]
    McpApp --> Ownership["OwnershipMatcher (Platform + Article-Stripped Token Sets)"]
    McpApp --> SyncSvc["SyncService (Health Poll + Pull Sync + Launch Proxy)"]
    McpApp --> External["IgdbClient (Twitch POST OAuth) + RommClient"]

    Routes --> DB
    Routes --> SyncSvc
    Routes --> Telemetry

    SyncSvc -->|"GET /health (State-Change Log Only)"| Handhelds
    SyncSvc -->|"GET /api/sync/snapshot (ETag + 304 + gzip)"| Handhelds
    SyncSvc -->|"POST /mcp Launch Proxy -> DELETE /mcp"| Handhelds
    SyncSvc --> DB
```

---

## 2. Runtime Stack, Packaging & Container Image

Defined in [`pyproject.toml`](../pyproject.toml) and [`Dockerfile`](../Dockerfile):

| Component | Version / Configuration | Notes |
|---|---|---|
| **Runtime** | Python `>=3.12` (`python:3.12-slim`) | `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, entrypoint `thormcp-hub` |
| **MCP SDK** | `mcp>=2.2.0,<3` (`MCPServer`) | Exposes both `streamable_http_app` (`/mcp`) and `sse_app` (`/sse`, `/messages/`) |
| **Web / ASGI** | `starlette>=0.45.0`, `uvicorn[standard]>=0.34.0` | Runs with `proxy_headers=True`, `forwarded_allow_ips="*"` for accurate client IP logs behind Traefik |
| **HTTP Client** | `httpx>=0.28.0` | Async client shared across handheld health/pull/launch proxy, IGDB, and RomM |
| **Validation** | `pydantic>=2.10.0` | Strictly validates `SyncSnapshotPayload` (`schema_version = 1`) |
| **Container User & Storage** | `groupadd -g 999` / `useradd -u 999 thormcp` | Non-root `UID/GID 999:999`, `/data` volume, built-in `urllib.request` `HEALTHCHECK` every 30s |

---

## 3. Package & Module Map

All production modules live under [`src/thormcp_hub/`](../src/thormcp_hub/):

| Module | Key Symbols | Responsibility |
|---|---|---|
| [`main.py`](../src/thormcp_hub/main.py) | `HealthAccessLogFilter`, `configure_logging`, `main` | Configures `HealthAccessLogFilter` (suppresses routine `200 GET /health` access logs), sets `httpx`/`httpcore` to `WARNING` above `DEBUG`, starts Uvicorn with `proxy_headers=True` |
| [`config.py`](../src/thormcp_hub/config.py) | `HubConfig`, `StaticDeviceConfig`, `VALID_SQLITE_JOURNAL_MODES`, `VALID_LOG_LEVELS` | Loads `.env`/env vars, enforces journal mode & log level allowlists, checks `config_warnings()`, resolves env fallback tokens (`token_for_device`) |
| [`app.py`](../src/thormcp_hub/app.py) | `ThorHubAuthAndCorsMiddleware`, `HubAppContext`, `create_hub_app` | Mounts `/`, `/health`, `/api/sync/*`, `/api/devices*`, `/sse`, `/mcp`; bounded 50 MB gzip decompression (`_gunzip_bounded`); Starlette lifespan startup/teardown |
| [`mcp_server.py`](../src/thormcp_hub/mcp_server.py) | `create_hub_mcp_server`, `TelemetryRecorder`, `CallTelemetryEntry` | Registers up to 8 MCP tools (`check_romm_server` and `launch_game_on_device` conditional) and 3 MCP resources (`thor://library/stats`, `thor://emulators/installed`, `thor://devices`) |
| [`db.py`](../src/thormcp_hub/db.py) | `HubDatabase`, `SCHEMA_SQL`, `VALID_SORT_OPTIONS` | SQLite + FTS5 persistence with `threading.RLock` and async `a_*` helpers via `asyncio.to_thread`; stable Hub `games.id` preservation; token storage |
| [`sync_service.py`](../src/thormcp_hub/sync_service.py) | `SyncService`, `mcp_url_to_base_url` | Handles snapshot push ingestion, periodic/on-demand pull sync (`If-None-Match` / `304`), background health polling with transition-only logging, and live Streamable HTTP launch proxying |
| [`models.py`](../src/thormcp_hub/models.py) | `SyncSnapshotPayload`, `SyncGame`, `SyncSaveFile`, `SyncEmulator`, `SyncRetroArchCore` | Pydantic v2 wire schema matching Android `SyncSnapshotModels.kt` (`schema_version = 1`) |
| [`catalog.py`](../src/thormcp_hub/catalog.py) | `PLATFORMS`, `normalize_platform`, `igdb_platform_ids_for`, `RomFilenameNormalizer`, `FtsQuerySanitizer` | 39-platform catalog mirror of Android `PlatformCatalog`, vendor-prefix normalization, IGDB ID reverse-mapping, and safe FTS5 prefix query sanitizer |
| [`ownership.py`](../src/thormcp_hub/ownership.py) | `OwnedLibraryIndex`, `OwnedEntry`, `match_local_for_igdb`, `match_local_for_romm`, `match_romm_for_igdb`, `summarize_owned_devices` | Exact + unordered article-stripped token-set title matcher with platform-aware filtering and per-device grouping |
| [`external.py`](../src/thormcp_hub/external.py) | `IgdbClient`, `RommClient` | Twitch OAuth2 `client_credentials` token cache (POST form body, 60s early refresh, `401` retry under `asyncio.Lock`), IGDB APICalypse client, and RomM `/api/platforms` + `/api/roms` client |

---

## 4. HTTP Transport, Security & Log Hygiene

### Pure ASGI Auth & CORS (`ThorHubAuthAndCorsMiddleware`)

Rather than Starlette `BaseHTTPMiddleware` (which buffers streaming responses and breaks long-lived SSE/Streamable HTTP connections), [`ThorHubAuthAndCorsMiddleware`](../src/thormcp_hub/app.py) operates directly on ASGI `(scope, receive, send)`:

- **Preflight & CORS:** Intercepts `HTTP OPTIONS` with `204 No Content` and injects CORS headers (`Authorization`, `Content-Type`, `Content-Encoding`, `Accept`, `Accept-Encoding`, `Mcp-Session-Id`, `Mcp-Protocol-Version`, `If-None-Match`; exposing `Mcp-Session-Id`, `Mcp-Protocol-Version`, `ETag`) on every response.
- **Split Constant-Time Bearer Auth (`hmac.compare_digest`):**
  - `/mcp`, `/sse`, `/messages` enforce `HUB_BEARER_TOKEN` (`realm="ThorMCP-Hub"`).
  - `/api/sync/*` and `/api/devices*` enforce `effective_sync_token` (`HUB_SYNC_TOKEN`, falling back to `HUB_BEARER_TOKEN` when blank; `realm="ThorMCP-Hub-Sync"`).
  - `/health` stays public for container/uptime checks; `/` HTML dashboard has no built-in login so Traefik + Authentik ForwardAuth can gate it cleanly.
- **DNS Rebinding Protection (`TransportSecuritySettings`):** `ALLOWED_HOSTS=*` disables Host-header rejection for homelab reverse proxies/LAN IPs; setting explicit comma-separated hosts enables SDK host validation.
- **Bounded Gzip Ingestion (`_gunzip_bounded`):** Rejects `POST /api/sync/push` request bodies or decompressed payloads over `MAX_SYNC_PAYLOAD_BYTES` (`50 MB`) with `HTTP 413` (`400` on malformed gzip or schema errors).

### Credential & Log Hygiene

- **No Secrets in URLs (`IgdbClient._get_access_token`):** Sends Twitch OAuth `client_id`, `client_secret`, and `grant_type=client_credentials` in the POST form body (`data={...}`), never as URL query string parameters (`params={...}`).
- **Quieted HTTP Client & Healthcheck Logs:** `configure_logging()` forces `httpx` and `httpcore` loggers to `WARNING` when `LOG_LEVEL` is `INFO` or higher, and attaches `HealthAccessLogFilter` to `uvicorn.access` so `200 OK GET /health` polls do not spam Docker logs while errors (`4xx`/`5xx`) remain logged.
- **State-Change Health Logs:** `SyncService.poll_device_health()` logs at `INFO` only when a device changes state (`ONLINE <-> OFFLINE`) and keeps steady-state checks at `DEBUG`.
- **Startup Config Diagnostics (`HubConfig.config_warnings`):** Emits clear startup warnings when `ROMM_BASE_URL` lacks credentials, IGDB credentials are partial, or `HUB_BEARER_TOKEN` is blank on `0.0.0.0`.

---

## 5. SQLite Persistence & Multi-Device FTS5 Schema (`HubDatabase`)

Configured in [`db.py`](../src/thormcp_hub/db.py) with `PRAGMA foreign_keys = ON`, `PRAGMA synchronous = NORMAL`, and `PRAGMA journal_mode = <HUB_SQLITE_JOURNAL_MODE>` (`WAL` by default for local SSDs/volumes; `DELETE` recommended when `/data` is NFS/SMB). All synchronous `sqlite3` calls sit behind `threading.RLock`, while async route/MCP callers await `asyncio.to_thread(...)` (`a_*` methods).

| Table | Purpose & Key Design Choices |
|---|---|
| `devices` | Tracks `device_id` (`PRIMARY KEY`), `device_name`, `app_version`, `lan_mcp_url`, `auth_required`, `retroarch_base_path`, `last_snapshot_hash`, `last_synced_at`, `last_seen_at`, `is_online`, `last_health_error`, `games_count`, `played_count`, and `total_storage_bytes`. |
| `games` | Stores all synced titles keyed by `UNIQUE(device_id, rom_path)` alongside original `device_game_id` (`games.id` on Android). Incremental ingests preserve existing Hub `id` rows via `UPDATE` so Hub game IDs stay stable across syncs. |
| `games_fts` | External-content FTS5 virtual table (`tokenize='unicode61'`) over `title`, `normalized_title`, `platform`, `genre`, `developer`, `publisher`, and `description`, kept synchronized by triggers `games_ai`, `games_ad`, and `games_au`. |
| `installed_emulators` | Per-device `PRIMARY KEY(device_id, package_name)` snapshot with `category` (`standalone`, `retroarch`, `launcher`, `custom`), version fields, and `supported_platforms_json`. |
| `retroarch_cores` | Per-device `PRIMARY KEY(device_id, core_name, file_name)` snapshot preserving core `path`, discovery `source`, and `supported_platforms_json`. |
| `device_tokens` | Dynamically managed handheld Bearer tokens written by `PUT/DELETE /api/devices/{device_id}/token`. Lookup precedence in `SyncService._resolve_device_token`: **SQLite `device_tokens` -> `DEVICE_TOKENS_JSON` -> `STATIC_DEVICES_JSON` -> `DEFAULT_DEVICE_BEARER_TOKEN`**. |
| `sync_history` | Audits `push`/`pull` sync outcomes (`updated`, `unchanged`, `error`) with timestamps, `duration_ms`, and `snapshot_hash`. Note: HTTP `304 Not Modified` pull checks update device health without inserting noisy `sync_history` rows. |

---

## 6. Sync Protocol (`schema_version = 1`), Polling & Live Launch Proxy

### Push & Pull Flow

- **Push (`POST /api/sync/push`):** Handhelds send `SyncSnapshotPayload` (optionally gzip-compressed). When `last_snapshot_hash == payload.snapshot_hash`, `HubDatabase.ingest_snapshot` skips rebuilding the `games`, `installed_emulators`, and `retroarch_cores` tables and only updates `device_name`, `lan_mcp_url`, `last_synced_at`, and `is_online`.
- **Pull (`GET /api/sync/snapshot`):** `SyncService.pull_from_device` strips `/mcp` or `/sse` to form the handheld base URL, sends `Accept-Encoding: gzip`, `Authorization: Bearer <device_token>` (if known), and `If-None-Match: "<last_snapshot_hash>"`. A `304 Not Modified` short-circuits cleanly; `401 Unauthorized` returns an actionable message referencing `DEVICE_TOKENS_JSON` or `PUT /api/devices/<id>/token`.
- **Background Workers:** `SyncService.start_background_tasks()` spawns `_health_poll_loop` (every `HEALTH_POLL_INTERVAL_SECONDS`, default `60s`) and optional `_pull_sync_loop` (when `PULL_SYNC_INTERVAL_SECONDS > 0`) inside Starlette's `lifespan` and cancels both cleanly on shutdown.

### Live Launch Proxy (`SyncService.proxy_launch_game`)

1. Looks up `device_id` and `device_game_id` from the Hub `games` row. If no `lan_mcp_url` is recorded, returns `launched = false` (`launch_method = "device_offline"`).
2. Calls `poll_device_health()` (`3s` timeout) immediately before launching. If offline/unreachable, returns `device_offline` cleanly without waiting on TCP retries.
3. Opens a transient Streamable HTTP MCP session against the handheld's `lan_mcp_url`:
   - `POST /mcp` (`method: "initialize"`, `protocolVersion: "2025-11-25"`) -> returns `device_auth_error` cleanly on `401` or captures `Mcp-Session-Id`.
   - `POST /mcp` (`method: "notifications/initialized"`).
   - `POST /mcp` (`method: "tools/call"`, `name: "launch_game_on_device"`, `arguments: {"game_id": device_game_id, ...}`).
   - `finally:` sends `DELETE /mcp` with `Mcp-Session-Id` so the handheld doesn't accumulate orphaned sessions.
4. Annotates the handheld's JSON result with `hub_game_id`, `device_id`, `device_name`, and `device_game_id`.

---

## 7. Catalog Parity, Multi-Device Ownership Matching & MCP Surface

- **Platform & Normalizer Parity ([`catalog.py`](../src/thormcp_hub/catalog.py)):** Mirrors Android's 39-platform `PlatformCatalog` (`nes` through `flash`, including `atari2600`, `atari5200`, `atari7800`, `pcenginecd`), vendor-prefix stripping (`nintendo `, `sony `, `sega `, `microsoft `, `atari `, `nec `, `snk ` + leading `-`), `RomFilenameNormalizer` (including `-decrypted` stripping), `FtsQuerySanitizer` (strips FTS reserved keywords and formats up to 12 prefix tokens `term*`), and IGDB ID/name reverse mapping (`normalize_igdb_platforms`).
- **Multi-Device Ownership ([`ownership.py`](../src/thormcp_hub/ownership.py)):** `OwnedLibraryIndex` indexes every `(device_id, device_name, normalized_title, platform)` row across all devices (or filtered by `device_id`) by exact `normalized_title` and unordered article-stripped token sets (`>= 2` tokens). `match_local_for_igdb`, `match_local_for_romm`, and `match_romm_for_igdb` prevent cross-platform false positives, while `summarize_owned_devices` produces `owned_devices: [{device_id, device_name, platforms}]`.
- **MCP Surface ([`mcp_server.py`](../src/thormcp_hub/mcp_server.py)):** Registers `search_local_library`, `get_local_game_details`, `list_installed_emulators`, `search_external_gamedb`, `list_devices`, and `sync_device_now` unconditionally, registers `check_romm_server` only when `config.is_romm_configured` is true, and registers `launch_game_on_device` only when `config.allow_launch_proxy` is true. Every call records execution duration and summary status in `TelemetryRecorder` (50-entry deque shown on `/`).

---

## 8. Local Development & Automated Test Suite (`11 Tests` / `5 Suites`)

### Setup & Local Commands

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run full pytest suite (11 tests)
pytest -v

# Start Hub locally with auto-created SQLite DB
HUB_DB_PATH=/tmp/thormcp-hub.db thormcp-hub

# Build local Docker image
docker build -t thormcp-hub:dev .
```

### Test Suites (`tests/`)

| Test Module | Tests | Coverage |
|---|---|---|
| [`test_catalog_and_ownership.py`](../tests/test_catalog_and_ownership.py) | 3 | Vendor-prefix platform normalization (`atari2600`/`5200`/`7800`, `pcenginecd`), `RomFilenameNormalizer` (`-decrypted`), `FtsQuerySanitizer`, multi-device platform-aware IGDB/RomM ownership & token-set matching |
| [`test_db_multidevice.py`](../tests/test_db_multidevice.py) | 1 | Multi-device ingest across two handhelds, Hub `id` stability on update, snapshot hash dedup (`unchanged`), FTS5 search, `size_desc` sort, launcher exclusion on `platform` filter, `other_device_copies` |
| [`test_mcp_e2e.py`](../tests/test_mcp_e2e.py) | 1 | Full Streamable HTTP MCP lifecycle (`401` guard -> `initialize` -> `notifications/initialized` -> `tools/list` -> `resources/read` -> all 8 tool calls with mocked IGDB/RomM + offline device fallback -> `DELETE /mcp`) |
| [`test_sync_and_proxy.py`](../tests/test_sync_and_proxy.py) | 1 | Auth guards on `/api/sync/*`, gzip `POST /api/sync/push`, snapshot hash dedup, on-demand pull `If-None-Match` -> `304`, live Streamable HTTP launch proxy (`initialize` -> `tools/call` -> `DELETE /mcp`), and `device_offline` fallback |
| [`test_security_ops_and_tokens.py`](../tests/test_security_ops_and_tokens.py) | 5 | Twitch OAuth credentials sent in POST form body (`data=`) never URL query string; `PUT/DELETE /api/devices/{id}/token` auth, precedence over `DEVICE_TOKENS_JSON`, and deletion; `HUB_SQLITE_JOURNAL_MODE` validation & `config_warnings()`; `HealthAccessLogFilter`; state-change-only handheld health logging |

---

## 9. CI/CD & Multi-Arch GHCR Publishing

- **[`ci.yml`](../.github/workflows/ci.yml):** Runs on every push or pull request targeting `main`; installs Python `3.12` + `pip install -e ".[dev]"` and executes `pytest -v`.
- **[`docker.yml`](../.github/workflows/docker.yml):** Runs on pushes to `main`, semver tags `v*.*.*`, and manual `workflow_dispatch`:
  1. Initializes QEMU and Docker Buildx.
  2. Authenticates to `ghcr.io` with `GITHUB_TOKEN` (`packages: write`).
  3. Builds and pushes multi-architecture images (`linux/amd64`, `linux/arm64`) to `ghcr.io/bboti86/thormcp-hub` tagged `:latest` / `:main` on `main`, and `:<version>` / `:<major>.<minor>` on `v*.*.*` tags using GitHub Actions BuildKit cache (`type=gha`).
