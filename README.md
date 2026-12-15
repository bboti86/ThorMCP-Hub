<div align="center">
  <h1>ThorMCP-Hub</h1>
  <p><strong>24/7 Offline-Capable &amp; Multi-Device Docker Companion Server for <a href="https://github.com/bboti86/ThorMCP">ThorMCP</a></strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-38BDF8.svg" alt="MIT License" /></a>
    <img src="https://img.shields.io/badge/Python-3.12%2B-38BDF8.svg" alt="Python 3.12+" />
    <img src="https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-0EA5E9.svg" alt="Docker Multi-Arch" />
    <a href="https://github.com/bboti86/ThorMCP"><img src="https://img.shields.io/badge/ThorMCP-v0.2.0%2B-22C55E.svg" alt="ThorMCP v0.2.0+" /></a>
  </p>
</div>

**ThorMCP-Hub** is a lightweight Python Docker homelab companion for **[ThorMCP](https://github.com/bboti86/ThorMCP)** (`v0.2.0+`).

When your AYN Thor or other Android gaming handhelds are powered off, asleep, or away from home, **ThorMCP-Hub** keeps a synchronized SQLite FTS5 mirror of your ROM libraries, per-game storage usage, save-state timestamps, and installed emulators online **24/7** — aggregates **multiple handhelds** under one MCP endpoint — and transparently proxies live `launch_game_on_device` commands whenever a handheld is awake on your LAN.

---

## Highlights

- **24/7 Offline Queryability:** Search owned games, disk usage, save activity, and installed emulators from any AI client even while handhelds are powered off.
- **First-Class Multi-Device Aggregation:** Sync multiple Android handhelds (`AYN Thor`, `Odin 2 Portal`, `Retroid Pocket`, etc.) into one unified library or scope any MCP call with `device_id` (plus automatic `other_device_copies` & multi-device `owned_devices`).
- **Hybrid Push + Pull Sync (`schema_version = 1`):**
  - Handhelds push gzipped snapshots automatically after indexing (`POST /api/sync/push`) with deterministic SHA-256 `snapshot_hash` deduplication.
  - Hub also supports on-demand (`sync_device_now`) and optional periodic pulls (`GET /api/sync/snapshot` with `ETag` / `304 Not Modified`).
- **Live Launch Proxying with Clean Offline Fallback:** Probes the target device's `/health` first; if online, opens a Streamable HTTP session and boots the game on the handheld screen (`launch_game_on_device`). If asleep/unreachable, returns `launched: false` (`device_offline`) cleanly without hanging.
- **Zero-Restart Handheld Token Management:** Register or rotate per-handheld Bearer tokens via `PUT /api/devices/<device_id>/token` without recreating your container or dropping active AI sessions.
- **Direct 24/7 IGDB & RomM Lookups:** Query IGDB v4 or your self-hosted RomM server directly from your homelab with platform-aware ownership checks across all synced devices.
- **Homelab-Ready:** Runs as non-root `UID/GID 999:999`, exposes a dark OLED status dashboard at `/`, filters noisy `/health` & `httpx` logs, and ships with a ready-to-use Docker Swarm + Traefik v3 + Authentik ForwardAuth stack.

---

## How Handhelds & the Hub Find Each Other

ThorMCP and ThorMCP-Hub coordinate over standard HTTP/HTTPS without needing mDNS or broadcast discovery:

1. **You point each handheld to the Hub once:** Enter your Hub URL (`http://192.168.1.50:8765` or `https://thormcp.home.example.org`) and `HUB_SYNC_TOKEN` in **ThorMCP → Settings → HOME HUB SYNC (MULTI-DEVICE)**.
2. **Handhelds self-register on every sync:** Whenever ThorMCP pushes a snapshot, it includes its unique `device_id`, friendly `device_name`, and current Wi-Fi `lan_mcp_url` (`http://<handheld-wifi-ip>:8765/mcp`).
3. **Hub tracks IP changes automatically:** The Hub records that LAN URL in SQLite and uses it for background `/health` checks, on-demand pull syncs (`sync_device_now`), and live launch proxying — automatically adapting if your router assigns the handheld a new DHCP address on Wi-Fi.
4. **Optional pull-only bootstrapping:** If you prefer the Hub to initiate the very first sync before the handheld pushes, pre-register the handheld in `.env` via `STATIC_DEVICES_JSON`.

---

## Deployment (Docker, Traefik v3, Authentik & Swarm)

### Option A — Single-Host Docker Compose (Recommended)

1. Pull or clone this repository on your homelab/NAS:

   ```bash
   git clone https://github.com/bboti86/ThorMCP-Hub.git
   cd ThorMCP-Hub
   cp .env.example .env
   ```

2. Ensure `/data` is writable by container `UID/GID 999:999` when using a host bind mount (`./data:/data`), or switch to a named Docker volume:

   ```bash
   mkdir -p data && sudo chown -R 999:999 data
   ```

3. Edit `.env` and generate strong random tokens (`openssl rand -hex 32`) for `HUB_BEARER_TOKEN` and `HUB_SYNC_TOKEN` (plus optional `IGDB_*` / `ROMM_*` credentials):

   ```env
   HUB_PORT=8765
   HUB_BEARER_TOKEN=your-secret-hub-bearer-token
   HUB_SYNC_TOKEN=your-secret-hub-sync-token
   ALLOWED_HOSTS=*
   ```

4. Start the service using the prebuilt multi-arch image (`ghcr.io/bboti86/thormcp-hub:latest`, `linux/amd64` + `linux/arm64`):

   ```bash
   docker compose up -d
   ```

5. Verify health and open the web status UI (`http://<homelab-ip>:8765/`):

   ```bash
   curl -s http://127.0.0.1:8765/health
   ```

*(Single-host behind **Traefik v3**? Attach the labels from Option C below to `thormcp-hub` in `docker-compose.yml`.)*

### Option B — Docker Swarm + Traefik v3 + Authentik ForwardAuth

A complete Swarm stack is provided in [`docker-compose.swarm.yml`](docker-compose.swarm.yml). When deploying SQLite on Docker Swarm or NFS/network shares, follow these 4 rules:

1. **Keep SQLite single-writer:** Keep `replicas: 1`, `update_config.order: stop-first`, and optionally pin placement to one Swarm node.
2. **Use `DELETE` journal mode on NFS:** Set `HUB_SQLITE_JOURNAL_MODE=DELETE` in `.env` if `/data` lives on NFS/SMB/CIFS (keep default `WAL` on local SSDs or Docker named volumes).
3. **Pass variables via `env_file: [.env]`:** `docker stack deploy` ignores `.env` for `${VAR}` YAML interpolation, so define config inside `.env` referenced by `env_file`.
4. **Never buffer MCP streams in Traefik:** Set `flushinterval=-1` on the Traefik service and keep compression/buffering middlewares disabled on MCP routes.

```bash
docker stack deploy -c docker-compose.swarm.yml thormcp
```

### Option C — Reverse Proxy Setup (Traefik v3 & Authentik ForwardAuth)

Keep the `/` HTML status dashboard behind Authentik SSO while allowing Bearer-authenticated AI clients and handheld sync traffic directly through using **either** method:

- **Method 1 — Higher-priority Traefik v3 bypass router (recommended):** Put `authentik@docker` only on the catch-all web router (`priority=10`), and create an API/MCP router (`priority=20`) without Authentik middleware. Note that **Traefik v3 requires separate single-argument `PathPrefix(...)` matchers joined with `||`**:

  ```yaml
  labels:
    - "traefik.enable=true"
    - "traefik.http.services.thormcp.loadbalancer.server.port=8765"
    - "traefik.http.services.thormcp.loadbalancer.responseforwarding.flushinterval=-1"
    # Dashboard router (Authentik SSO)
    - "traefik.http.routers.thormcp-web.rule=Host(`thormcp.home.example.org`)"
    - "traefik.http.routers.thormcp-web.entrypoints=websecure"
    - "traefik.http.routers.thormcp-web.tls=true"
    - "traefik.http.routers.thormcp-web.priority=10"
    - "traefik.http.routers.thormcp-web.middlewares=authentik@docker"
    # API + MCP router (Bearer-protected by ThorMCP-Hub; bypasses ForwardAuth)
    - "traefik.http.routers.thormcp-api.rule=Host(`thormcp.home.example.org`) && (PathPrefix(`/mcp`) || PathPrefix(`/sse`) || PathPrefix(`/messages`) || PathPrefix(`/api/sync`) || PathPrefix(`/api/devices`) || PathPrefix(`/health`))"
    - "traefik.http.routers.thormcp-api.entrypoints=websecure"
    - "traefik.http.routers.thormcp-api.tls=true"
    - "traefik.http.routers.thormcp-api.priority=20"
  ```

- **Method 2 — Authentik Proxy Provider Unauthenticated Paths regex:** If routing all paths through Authentik ForwardAuth, add this regex under **Advanced protocol settings → Unauthenticated paths**:

  ```regex
  ^/(mcp|sse|messages|api/sync|api/devices|health)(/.*)?$
  ```

---

## Pairing Android Handhelds (Multi-Device Setup)

Requires **ThorMCP v0.2.0+** on each handheld:

1. Open **ThorMCP** on the handheld → **Settings** → **HOME HUB SYNC (MULTI-DEVICE)**.
2. Set a friendly **Device Name** (e.g. `AYN Thor`, `Odin 2 Portal`) and keep or customize the unique **Device ID**.
3. Enter your **ThorMCP-Hub Base URL** (`http://192.168.1.50:8765` or `https://thormcp.home.example.org`).
4. Paste your **Hub Sync / Bearer Token** (`HUB_SYNC_TOKEN`, or `HUB_BEARER_TOKEN` if `HUB_SYNC_TOKEN` is blank).
5. Leave **Auto-Sync After Index** ON, tap **Test Connection**, and tap **Sync Now** (or use **Sync Hub** on the handheld **Dashboard**).

### Optional: Enable Pull Sync & Live Launch Proxy (Hub → Handheld)

If Bearer authentication is enabled on a handheld (`ThorMCP → Settings → Optional Bearer API Token`), give the Hub that handheld token using **either**:

- **Live API *(recommended — zero restart, persisted in SQLite)*:**

  ```bash
  curl -X PUT https://thormcp.home.example.org/api/devices/<device_id>/token \
    -H "Authorization: Bearer YOUR_HUB_SYNC_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"bearer_token":"YOUR_HANDHELD_BEARER_TOKEN"}'
  ```

  *(To delete a stored token later: `curl -X DELETE https://thormcp.home.example.org/api/devices/<device_id>/token -H "Authorization: Bearer YOUR_HUB_SYNC_TOKEN"`.)*

- **Static `.env` map:** Set `DEVICE_TOKENS_JSON` (or `DEFAULT_DEVICE_BEARER_TOKEN` if shared across devices):

  ```env
  DEVICE_TOKENS_JSON={"ayn-thor-a1b2c3":"handheld-1-token","odin2-d4e5f6":"handheld-2-token"}
  ```

*(Tokens saved via `PUT /api/devices/<device_id>/token` override `DEVICE_TOKENS_JSON` and `DEFAULT_DEVICE_BEARER_TOKEN`.)*

---

## Connecting AI Clients

Point your MCP clients to `https://thormcp.home.example.org/mcp` (or `http://<HOMELAB_IP>:8765/mcp`) using `HUB_BEARER_TOKEN`. Legacy SSE is also available at `/sse`.

### Google Antigravity (CLI, App & IDE)

```bash
# Register globally (~/.gemini/config/mcp_config.json)
agy mcp add --type http \
  -H "Authorization: Bearer YOUR_HUB_BEARER_TOKEN" \
  thormcp-hub https://thormcp.home.example.org/mcp
```

Or in `~/.gemini/config/mcp_config.json` / `.agents/mcp_config.json`:

```json
{
  "mcpServers": {
    "thormcp-hub": {
      "serverUrl": "https://thormcp.home.example.org/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_HUB_BEARER_TOKEN"
      }
    }
  }
}
```

### Claude Code CLI

```bash
claude mcp add --transport http thormcp-hub https://thormcp.home.example.org/mcp \
  --header "Authorization: Bearer YOUR_HUB_BEARER_TOKEN"
```

### Claude Desktop (HTTPS Connector or LAN HTTP Bridge)

- If `ThorMCP-Hub` is exposed over **HTTPS** with a trusted cert, add `https://thormcp.home.example.org/mcp` directly in Claude Desktop / Web Connectors.
- For **HTTP-only LAN** (`http://<HOMELAB_IP>:8765/mcp`), bridge via `mcp-remote` in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "thormcp-hub": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "http://192.168.1.50:8765/mcp",
        "--allow-http",
        "--header",
        "Authorization:Bearer YOUR_HUB_BEARER_TOKEN"
      ]
    }
  }
}
```

### Cursor, VS Code & Windsurf

- **Cursor (`~/.cursor/mcp.json`)** / **Windsurf (`~/.codeium/windsurf/mcp_config.json`):** Use `"url"` (Cursor) or `"serverUrl"` (Windsurf) pointing to `https://thormcp.home.example.org/mcp` with `"Authorization": "Bearer YOUR_HUB_BEARER_TOKEN"`.
- **VS Code (`.vscode/mcp.json`):**

```json
{
  "servers": {
    "thormcp-hub": {
      "type": "http",
      "url": "https://thormcp.home.example.org/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_HUB_BEARER_TOKEN"
      }
    }
  }
}
```

### Cloud AI Clients & Quick Smoke Test

- **Cloud AI Clients (ChatGPT Connectors, Claude Web/Mobile):** Expose `ThorMCP-Hub` via Traefik HTTPS (with `HUB_BEARER_TOKEN` required and `ALLOWED_HOSTS=*` or your public domain) and register `https://thormcp.home.example.org/mcp`.
- **Quick check (`curl` & MCP Inspector):**

  ```bash
  curl -s https://thormcp.home.example.org/health | jq
  npx -y @modelcontextprotocol/inspector
  ```

---

## Home Assistant Integration (MCP & Voice Commands)

You can query your handheld game libraries, check storage space, get IGDB/RomM recommendations, and launch games **hands-free via Home Assistant Assist** (`"Hey Nabu"` / Home Assistant Voice Preview Edition / Android Assist widget).

- **Why use `ThorMCP-Hub` for Home Assistant:** Home Assistant's MCP Client stays connected and refreshes its tool catalog every 30 minutes. Connecting Home Assistant to **24/7 `ThorMCP-Hub`** keeps voice queries working even when your handhelds are asleep or powered off, while still proxying `launch_game_on_device` live whenever a handheld is awake.
- **Pick the right Home Assistant integration:** Home Assistant has two opposite MCP integrations. Use **`Model Context Protocol Client`** (`mcp`, which gives Assist tools from ThorMCP) — *not* `Model Context Protocol` (`mcp_server`, which exposes Home Assistant entities to Claude/ChatGPT).

### Authentication Setup (Static Bearer Token Note)

Home Assistant's built-in **Model Context Protocol Client** integration supports unauthenticated URLs or OAuth 2.0 (triggered automatically on `HTTP 401`), and does **not** currently provide a UI field for a static `Authorization: Bearer <token>` header. Choose either homelab pattern below:

- **Option A — Traefik v3 IP-Restricted Header Injection *(Recommended when `HUB_BEARER_TOKEN` is set)*:** Create a LAN/internal-only Traefik router restricted to your Home Assistant host's IP (`192.168.1.20/32`) that injects `Authorization: Bearer YOUR_HUB_BEARER_TOKEN` cleanly upstream:

  ```yaml
  labels:
    # Restrict access strictly to your Home Assistant host IP
    - "traefik.http.middlewares.thormcp-ha-allow.ipallowlist.sourcerange=192.168.1.20/32"
    # Inject HUB_BEARER_TOKEN for Home Assistant (keep compose/dynamic files chmod 600, never commit real tokens)
    - "traefik.http.middlewares.thormcp-ha-auth.headers.customrequestheaders.Authorization=Bearer YOUR_HUB_BEARER_TOKEN"
    - "traefik.http.routers.thormcp-ha.rule=Host(`thormcp-ha.home.example.org`) && (PathPrefix(`/mcp`) || PathPrefix(`/sse`) || PathPrefix(`/messages`))"
    - "traefik.http.routers.thormcp-ha.entrypoints=websecure"
    - "traefik.http.routers.thormcp-ha.tls=true"
    - "traefik.http.routers.thormcp-ha.service=thormcp"
    # Use `@swarm` instead of `@docker` when deploying under Docker Swarm provider
    - "traefik.http.routers.thormcp-ha.middlewares=thormcp-ha-allow@docker,thormcp-ha-auth@docker"
  ```

- **Option B — Private LAN / Docker Network (No Auth):** If `ThorMCP-Hub` is strictly unreachable from the internet and `HUB_BEARER_TOKEN` is blank, point Home Assistant directly to `http://192.168.1.50:8765/mcp` (or `http://thormcp-hub:8765/mcp` on a shared Docker network).

### Step 1 — Add `Model Context Protocol Client` in Home Assistant

1. In Home Assistant, go to **Settings → Devices & services → Add Integration**.
2. Search for **Model Context Protocol Client** and select it.
3. Enter your Hub Streamable HTTP URL (e.g., `https://thormcp-ha.home.example.org/mcp` or `http://192.168.1.50:8765/mcp`). Home Assistant tries **Streamable HTTP** first and falls back to **SSE** automatically.
4. Click **Submit**.

> **Note:** Home Assistant's MCP Client imports **MCP Tools** only (not MCP Resources such as `thor://...`). All Hub tools (`search_local_library`, `get_local_game_details`, `list_installed_emulators`, `search_external_gamedb`, `check_romm_server`, `launch_game_on_device`, `list_devices`, and `sync_device_now`) are imported automatically and refreshed every 30 minutes.

### Step 2 — Enable ThorMCP Tools on Your AI Conversation Agent

Requires a tool-capable AI conversation agent integration in Home Assistant (**OpenAI Conversation**, **Google Generative AI**, **Anthropic**, or local **Ollama** running a tool-calling model):

1. Open **Settings → Devices & services**, select your AI conversation agent integration, and click the **cogwheel** icon next to your agent.
2. Under **AI tools**, enable the **ThorMCP-Hub** tool set alongside **Device control** (so the same assistant can control smart home devices and query/launch retro games).
3. *(Recommended for crisp voice replies)* Add guidance like this to the agent's **Instructions** box:
   ```text
   When asked about handheld games, libraries, storage, or launching games, use the ThorMCP-Hub tools. Keep spoken responses concise (1-3 short sentences suitable for text-to-speech). Before calling launch_game_on_device, look up the exact game_id via search_local_library first; if a handheld is offline, tell the user clearly.
   ```
4. Click **Submit**.

### Step 3 — Wire Up Voice Commands in Assist

1. Go to **Settings → Voice assistants**, open your assistant (or click **Add assistant**).
2. Set **Conversation agent** to the AI agent configured in Step 2.
3. Enable **Prefer handling commands locally** so fast smart-home commands (`"Turn off the living room lights"`) resolve locally without LLM latency, while gaming questions and launch requests fall through to the AI agent + ThorMCP tools.
4. Under **Speech-to-text**, use an open-vocabulary engine such as **Whisper** or Home Assistant Cloud *(avoid Speech-to-Phrase alone, since fixed-grammar models cannot transcribe arbitrary game titles)*.
5. Under **Text-to-speech**, pick **Piper** or Cloud TTS.
6. Speak to Assist via **Home Assistant Voice Preview Edition** (or any ESP32 voice satellite), the **Home Assistant Companion app** (Assist widget/shortcut), or the web Assist dialog.

### Step 4 — Example Voice Commands & Debugging

- *"Which Switch or PS2 games on my AYN Thor use the most storage space?"*
- *"Do I have Chrono Trigger saved on any of my handhelds, and when did I last play it?"*
- *"Recommend a tactical RPG on GBA that I don't own yet, or check if one is on RomM."*
- *"Launch Super Mario World on my AYN Thor."* *(With **Overlay** permission granted on the handheld, it boots directly on screen!)*
- *"Dim the living room lights to 20 percent and launch Exit on my AYN Thor."*

To inspect tool arguments and responses while tuning voice prompts, check **Settings → Voice assistants → ⋮ → Debug** or expand **Show details** in the desktop web Assist dialog.

---

## What You Can Ask & MCP Reference

### Tools (`8` Total)

| Tool | Purpose | Key Inputs |
|---|---|---|
| `search_local_library` | FTS5 search across all synced handhelds (or scoped to one `device_id`) with exact per-game disk sizes | `query?`, `platform?`, `genre?`, `has_save_data?`, `sort_by?` (`default`, `size_desc`, `size_asc`, `title`, `last_played`), `limit?`, `device_id?` |
| `get_local_game_details` | Full metadata, ROM + save disk usage (`total_disk_bytes`/`total_disk_mb`), save timestamps, compatible emulators, and `other_device_copies` | `game_id?`, `title?`, `device_id?` |
| `list_installed_emulators` | Installed standalone emulators, frontends, and RetroArch cores per device (excludes launchers when filtered by `platform`) | `platform?`, `device_id?` |
| `search_external_gamedb` | Queries IGDB v4 and tags results with platform-aware `OWNED_ON_DEVICE`, `AVAILABLE_ON_ROMM`, `NOT_OWNED`, `owned_platforms`, and `owned_devices` | `query`, `platform?`, `genre?`, `similar_to?`, `exclude_owned?`, `device_id?` |
| `check_romm_server` | *(Active when `ROMM_*` configured)* Searches RomM `/api/roms` and tags ownership across synced handhelds (`owned_devices`) | `query`, `platform?`, `device_id?` |
| `launch_game_on_device` | *(Active when `ALLOW_LAUNCH_PROXY=true`)* Probes target handheld and proxies `launch_game_on_device` if awake, or returns `device_offline` cleanly | `game_id`, `device_id?`, `emulator_package?` |
| `list_devices` | Lists all registered handhelds with online/offline status, game counts, total storage, and sync timestamps | *(none)* |
| `sync_device_now` | Triggers an on-demand pull sync (`GET /api/sync/snapshot` with `ETag` / `304`) from one handheld or all handhelds | `device_id?` |

### Resources (`3` Total)

| URI | Description |
|---|---|
| `thor://library/stats` | Aggregate totals across all synced devices, per-platform counts & storage (`storage_bytes`, `storage_mb`), and per-device breakdowns |
| `thor://emulators/installed` | Combined installed emulators, frontends, and RetroArch cores across synced handhelds |
| `thor://devices` | Live device registry (online/offline status, counts, `last_synced_at`, `last_health_error`) and recent sync history |

### Example Multi-Device & Offline Prompts

- *"Even though my AYN Thor is turned off right now, which PS2 and Switch games on it take up the most storage (`sort_by=size_desc`)?"*
- *"Compare which handhelds (`list_devices` / `thor://library/stats`) have the largest backlog, and check `other_device_copies` for games duplicated across both devices."*
- *"Recommend 10 GBA or SNES tactical RPGs via IGDB that aren't on any of my handhelds (`exclude_owned=true`) and tell me if any are on RomM."*
- *"Check `list_devices`; if my AYN Thor is online, launch Super Mario World on it, and let me know cleanly if it's asleep."*
- *"Run `sync_device_now` for my AYN Thor to pull any new saves I just created."*

---

## HTTP & REST Endpoints Quick Reference

| Endpoint | Auth Required | Purpose |
|---|---|---|
| `GET /` | Authentik SSO *(optional, via Traefik)* | Compact dark OLED HTML status dashboard |
| `GET /health` | None | Healthcheck JSON (`status`, `version`, `devices_count`, `online_devices_count`, `indexed_games`, feature flags) |
| `POST` / `GET` / `DELETE /mcp` | `HUB_BEARER_TOKEN` | MCP Streamable HTTP endpoint |
| `GET /sse` & `POST /messages/` | `HUB_BEARER_TOKEN` | Legacy MCP HTTP + SSE transport |
| `GET /api/sync/ping` | `HUB_SYNC_TOKEN` | Connectivity & auth check used by ThorMCP **Test Connection** |
| `POST /api/sync/push` | `HUB_SYNC_TOKEN` | Gzipped or plain JSON snapshot ingestion (`max 50 MB`, `schema_version = 1`) |
| `GET /api/devices` | `HUB_SYNC_TOKEN` | JSON list of registered handhelds and their status |
| `PUT /api/devices/{device_id}/token` | `HUB_SYNC_TOKEN` | Persist/rotate a handheld's local Bearer token without restarting (`{"bearer_token":"..."}`) |
| `DELETE /api/devices/{device_id}/token` | `HUB_SYNC_TOKEN` | Remove a persisted per-device Bearer token |

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `HUB_HOST` | `0.0.0.0` | Listen address inside container. |
| `HUB_PORT` | `8765` | HTTP server port. |
| `HUB_DB_PATH` | `/data/thormcp-hub.db` | SQLite database file path. |
| `HUB_SQLITE_JOURNAL_MODE` | `WAL` | SQLite `PRAGMA journal_mode` (`WAL` for local SSD/volumes; `DELETE` recommended on NFS/network shares). |
| `LOG_LEVEL` | `INFO` | Logging level (`INFO` suppresses noisy 200 `/health` & `httpx`/`httpcore` logs; `DEBUG` enables full traces). |
| `HUB_BEARER_TOKEN` | *(empty)* | Bearer token required for `/mcp`, `/sse`, and `/messages/`. |
| `HUB_SYNC_TOKEN` | `HUB_BEARER_TOKEN` | Bearer token required for `/api/sync/*` and `/api/devices*`. Defaults to `HUB_BEARER_TOKEN` when blank. |
| `ALLOWED_HOSTS` | `*` | `*` disables DNS rebinding Host rejection for homelab reverse proxies/LAN; or set a comma-separated Host allowlist. |
| `HEALTH_POLL_INTERVAL_SECONDS` | `60` | Background `<device>/health` polling interval (`0` disables; logs only online/offline state changes at `INFO`). |
| `PULL_SYNC_INTERVAL_SECONDS` | `0` | Optional periodic snapshot pull interval (`0` disables periodic pulls; `sync_device_now` still works). |
| `ALLOW_LAUNCH_PROXY` | `true` | Expose `launch_game_on_device` proxy tool. |
| `DEVICE_TOKENS_JSON` | `{}` | Static JSON map of `{"device_id": "handheld_bearer_token"}` for pull/launch proxy calls. |
| `DEFAULT_DEVICE_BEARER_TOKEN` | *(empty)* | Fallback Bearer token for handhelds without an entry in SQLite `device_tokens`, `DEVICE_TOKENS_JSON`, or `STATIC_DEVICES_JSON`. |
| `STATIC_DEVICES_JSON` | `[]` | Optional JSON list of pull-only handhelds (`device_id`, `device_name`, `lan_mcp_url`, optional `bearer_token`) seeded on startup. |
| `IGDB_CLIENT_ID` / `IGDB_CLIENT_SECRET` | *(empty)* | Twitch Developer Portal `client_credentials` for IGDB API v4 (`https://localhost` redirect URI). |
| `ROMM_BASE_URL` / `ROMM_API_TOKEN` / `ROMM_USERNAME` / `ROMM_PASSWORD` | *(empty)* | Self-hosted RomM server connection (`ROMM_API_TOKEN` Bearer auth or `ROMM_USERNAME`+`ROMM_PASSWORD` Basic Auth). |

---

## Troubleshooting

- **Container fails with `sqlite3.OperationalError: attempt to write a readonly database`:** Host bind mounts (`./data:/data`) are often created owned by `root:root`. Run `sudo chown -R 999:999 ./data` (matching the container's `thormcp` user) or use a named Docker volume.
- **Handheld **Test Connection** / **Sync Now** fails or receives HTML login page:** Check that **Hub Sync / Bearer Token** matches `HUB_SYNC_TOKEN` (or `HUB_BEARER_TOKEN` if unset), and ensure Traefik/Authentik bypasses `/api/sync`, `/api/devices`, `/mcp`, `/sse`, `/messages`, and `/health`.
- **`sync_device_now` or `launch_game_on_device` returns `401 Unauthorized`:** Register the handheld's local Bearer token on the Hub via `PUT /api/devices/<device_id>/token` (or `DEVICE_TOKENS_JSON`).
- **`launch_game_on_device` returns `device_offline`:** Expected whenever the handheld is asleep, powered off, away from home LAN, or ThorMCP server is stopped; all library, emulator, IGDB, and RomM tools remain online.
- **SQLite locking or `-wal` issues on NFS / Swarm:** Set `HUB_SQLITE_JOURNAL_MODE=DELETE` in `.env` and keep `replicas: 1` with `update_config.order: stop-first` in Swarm.
- **RomM or IGDB tool missing after startup:** Check `docker logs` for startup warnings (`config_warnings()`) — both `IGDB_CLIENT_ID` + `IGDB_CLIENT_SECRET` (or `ROMM_BASE_URL` + credentials) must be set together.
- **Streaming hangs behind Traefik:** Ensure `traefik.http.services.thormcp.loadbalancer.responseforwarding.flushinterval=-1` is set and remove any `compress` / `buffering` middlewares from `/mcp` and `/sse`.
- **Home Assistant prompts for OAuth Client ID & Secret when adding the MCP URL:** Home Assistant's `Model Context Protocol Client` interprets `HTTP 401 Unauthorized` as OAuth 2.0 and does not support static Bearer headers natively. See [Authentication Setup (Static Bearer Token Note)](#authentication-setup-static-bearer-token-note) above for IP-restricted Traefik header injection (`ipAllowList` + `customRequestHeaders`) or private internal LAN options.

---

## Architecture, Local Development & Contributing

For system diagrams, SQLite FTS5 schema & sync wire contract internals, pure ASGI middleware security design, local Python setup, `pytest` suite overview, and multi-arch GHCR CI/CD workflows, see **[Technical Architecture & Development Guide](docs/ARCHITECTURE.md)**.

---

## License

Licensed under the **MIT License** — see [LICENSE](LICENSE) for details.
