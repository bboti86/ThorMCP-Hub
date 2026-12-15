# ThorMCP-Hub

**Multi-device Docker homelab companion hub and 24/7 offline-capable MCP server for [ThorMCP](https://github.com/bboti86/ThorMCP).**

When your AYN Thor or other Android gaming handhelds are powered off, asleep, or away from home, **ThorMCP-Hub** keeps a synchronized SQLite FTS5 mirror of your libraries, disk usage, save timestamps, and installed emulators online 24/7 — and automatically proxies live `launch_game_on_device` requests when a handheld is awake on your LAN.

---

## Key Features

- **24/7 Offline Availability:** Query your ROM libraries, saves, disk space, and emulators from any AI client even while handhelds are turned off.
- **First-Class Multi-Device Support:** Sync two or more Android handhelds (`AYN Thor`, `Odin 2 Portal`, `Retroid Pocket`, etc.) into one unified MCP endpoint, or filter any tool call with `device_id`.
- **Hybrid Push + Pull Sync (`schema_version = 1`):**
  - Handhelds push gzipped incremental snapshots automatically after re-indexing (`POST /api/sync/push` with SHA-256 `snapshot_hash` deduplication).
  - Hub can also pull on-demand (`sync_device_now`) or periodically via `GET /api/sync/snapshot` with `ETag` / `304 Not Modified`.
- **Live Launch Proxying:** When the target handheld responds to `/health`, `launch_game_on_device` transparently opens a Streamable HTTP MCP session on the device and launches the game; when the device is offline, it returns a clean `device_offline` status instead of timing out or erroring.
- **Direct 24/7 IGDB & RomM Lookups:** Search IGDB v4 or your self-hosted RomM server directly from the homelab hub, annotated with `owned_devices` and platform-aware ownership across every synced handheld.
- **Web Status Dashboard:** Compact dark OLED status UI at `/` displaying synced devices, online/offline badges, library totals, and recent MCP tool calls.

---

## Quick Start (Docker Compose)

1. Clone this repository on your homelab server (or pull the prebuilt image from `ghcr.io/bboti86/thormcp-hub:latest`):

   ```bash
   git clone https://github.com/bboti86/ThorMCP-Hub.git
   cd ThorMCP-Hub
   cp .env.example .env
   ```

2. If using a host bind mount (`./data:/data`), make sure UID/GID `999:999` (the non-root `thormcp` user inside the container) can write to it (or use a named Docker volume):

   ```bash
   mkdir -p data && sudo chown -R 999:999 data
   ```

3. Edit `.env` and set strong random tokens (`openssl rand -hex 32`) for `HUB_BEARER_TOKEN` / `HUB_SYNC_TOKEN` (plus optional `IGDB_*` / `ROMM_*` credentials):

   ```env
   HUB_PORT=8765
   HUB_BEARER_TOKEN=your-secret-hub-bearer-token
   ```

4. Start the container:

   ```bash
   docker compose up -d
   ```

   *(Deploying on **Docker Swarm** behind Traefik / Authentik or NFS? See [`docker-compose.swarm.yml`](docker-compose.swarm.yml). Keep SQLite single-writer via `replicas: 1`, `update_config.order: stop-first`, and set `HUB_SQLITE_JOURNAL_MODE=DELETE` if `/data` sits on NFS.)*

5. Verify it is healthy:

   ```bash
   curl http://127.0.0.1:8765/health
   ```

   Open `http://<homelab-ip>:8765/` in a browser for the live multi-device status dashboard.

---

## Pairing Android Handhelds (Multi-Device Setup)

Requires **ThorMCP v0.2.0+** on each Android device:

1. Open **ThorMCP** → **Settings** → **HOME HUB SYNC (MULTI-DEVICE)**.
2. Set a friendly **Device Name** (e.g. `AYN Thor`, `Odin 2`) and review/keep the unique **Device ID**.
3. Enter **Hub Base URL** (e.g. `http://192.168.1.50:8765` or `https://thormcp.home.example.com`).
4. Enter the **Hub Sync / Bearer Token** (`HUB_SYNC_TOKEN`, or `HUB_BEARER_TOKEN` if `HUB_SYNC_TOKEN` is left blank).
5. Tap **Test Connection**, then **Sync Now** (or leave **Auto-Sync After Index** enabled so every re-index pushes automatically).

### Optional: Allow Live Remote Launches & Pull Sync from Hub → Handhelds

If Bearer auth is enabled on a handheld's local ThorMCP server, register its device token using **either**:

- **Live API (no container restart required, persisted in `/data`):**

  ```bash
  curl -X PUT https://<hub-url>/api/devices/ayn-thor-a1b2c3/token \
    -H "Authorization: Bearer $HUB_SYNC_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"bearer_token":"handheld-bearer-token"}'
  ```

  *(To remove a stored token, send `DELETE /api/devices/<device_id>/token`.)*

- **Static `.env` map:** Set `DEVICE_TOKENS_JSON` (or `DEFAULT_DEVICE_BEARER_TOKEN` if shared):

  ```env
  DEVICE_TOKENS_JSON={"ayn-thor-a1b2c3":"handheld-1-bearer-token","odin2-d4e5f6":"handheld-2-bearer-token"}
  ```

*(Database-stored tokens via `PUT /api/devices/<device_id>/token` take precedence over env vars.)*

---

## Reverse Proxy (Traefik & Authentik ForwardAuth)

`ThorMCP-Hub` works behind **Traefik v3** and **Authentik**:

- **Traefik stream flushing:** Set `traefik.http.services.thormcp.loadbalancer.responseforwarding.flushinterval=-1` so `/mcp` (Streamable HTTP) and `/sse` responses are never buffered, and do not attach `compress` or `buffering` middlewares to MCP routes.
- **Authentik ForwardAuth on `/` + API pass-through:** Keep the `/` HTML dashboard behind Authentik SSO while allowing Bearer-authenticated clients and handhelds through **either** by:
  - Setting **Unauthenticated paths** on your Authentik Proxy Provider to:
    ```regex
    ^/(mcp|sse|messages|api/sync|api/devices|health)(/.*)?$
    ```
  - **Or** adding a higher-priority Traefik v3 bypass router without Authentik middleware (as shown in [`docker-compose.swarm.yml`](docker-compose.swarm.yml)), using separate single-argument `PathPrefix(...)` rules joined by `||`.

---

## Connecting AI Clients

Point your MCP client (Claude Desktop, Antigravity CLI, Cursor, Windsurf, Cline, etc.) at the Hub instead of individual handhelds:

```json
{
  "mcpServers": {
    "thormcp-hub": {
      "type": "http",
      "url": "http://<homelab-ip>:8765/mcp",
      "headers": {
        "Authorization": "Bearer your-secret-hub-bearer-token"
      }
    }
  }
}
```

Legacy SSE transport is also available at `http://<homelab-ip>:8765/sse`.

---

## MCP Tools & Resources

### Tools
| Tool | Purpose |
|---|---|
| `search_local_library` | FTS5 search across all synced handhelds (or filter by `device_id`, `platform`, `genre`, `has_save_data`, `sort_by`). |
| `get_local_game_details` | Full metadata, ROM/save disk usage, save timestamps, compatible emulators, and `other_device_copies`. |
| `list_installed_emulators` | Installed standalone emulators, frontends, and RetroArch cores per device (excludes launchers on `platform` filter). |
| `search_external_gamedb` | Queries IGDB v4 and tags results with multi-device `owned_devices`, `owned_platforms`, and RomM availability. |
| `check_romm_server` | *(Registered when `ROMM_*` configured)* Queries RomM `/api/roms` and checks ownership across all synced handhelds. |
| `launch_game_on_device` | *(Registered when `ALLOW_LAUNCH_PROXY=true`)* Proxies launch to target device if online, or returns `device_offline`. |
| `list_devices` | Lists all registered handhelds with live online/offline status, game counts, storage, and sync timestamps. |
| `sync_device_now` | Triggers an on-demand pull sync (`GET /api/sync/snapshot`) from one device or all devices. |

### Resources
- `thor://library/stats` — Aggregate totals, per-platform stats, and per-device breakdowns.
- `thor://emulators/installed` — Combined installed emulators and RetroArch cores across synced devices.
- `thor://devices` — Registered device statuses and recent sync history.

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `HUB_HOST` | `0.0.0.0` | Listen address inside container. |
| `HUB_PORT` | `8765` | HTTP server port. |
| `HUB_DB_PATH` | `/data/thormcp-hub.db` | SQLite database file path. |
| `HUB_SQLITE_JOURNAL_MODE` | `WAL` | SQLite `PRAGMA journal_mode` (`WAL` for local SSD/volumes; `DELETE` recommended on NFS). |
| `LOG_LEVEL` | `INFO` | App log level (`DEBUG` enables `httpx`/`httpcore` traces; `INFO` silences routine 200 `/health` noise). |
| `HUB_BEARER_TOKEN` | *(empty)* | Bearer token required for `/mcp` and `/sse` requests. |
| `HUB_SYNC_TOKEN` | `HUB_BEARER_TOKEN` | Bearer token required for `/api/sync/*` and `/api/devices*` endpoints. |
| `ALLOWED_HOSTS` | `*` | `*` disables DNS rebinding Host rejection for reverse proxies/LAN; set comma-separated list to restrict. |
| `HEALTH_POLL_INTERVAL_SECONDS` | `60` | Interval to poll `<device>/health` (`0` disables; logs only online/offline state changes at `INFO`). |
| `PULL_SYNC_INTERVAL_SECONDS` | `0` | Optional periodic snapshot pull interval (`0` disables). |
| `ALLOW_LAUNCH_PROXY` | `true` | Expose `launch_game_on_device` proxy tool. |
| `DEVICE_TOKENS_JSON` | `{}` | JSON map of `{"device_id": "device_bearer_token"}` for pull/launch proxy calls. |
| `DEFAULT_DEVICE_BEARER_TOKEN` | *(empty)* | Fallback Bearer token for handhelds not in `DEVICE_TOKENS_JSON`. |
| `STATIC_DEVICES_JSON` | `[]` | Optional JSON list of pull-only handhelds to pre-register on startup. |
| `IGDB_CLIENT_ID` / `IGDB_CLIENT_SECRET` | *(empty)* | Twitch OAuth credentials for IGDB API v4. |
| `ROMM_BASE_URL` / `ROMM_API_TOKEN` / `ROMM_USERNAME` / `ROMM_PASSWORD` | *(empty)* | Self-hosted RomM server credentials. |

---

## Local Development & Tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
thormcp-hub
```

## License

MIT License — see [LICENSE](LICENSE).
