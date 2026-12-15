from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hmac
import html
import json
import logging
from typing import Any, AsyncIterator

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from thormcp_hub import __version__
from thormcp_hub.config import HubConfig
from thormcp_hub.db import HubDatabase
from thormcp_hub.external import IgdbClient, RommClient
from thormcp_hub.mcp_server import TelemetryRecorder, create_hub_mcp_server
from thormcp_hub.models import SyncSnapshotPayload
from thormcp_hub.sync_service import SyncService

MAX_SYNC_PAYLOAD_BYTES = 50 * 1024 * 1024


def _constant_time_bearer_matches(auth_header: str, expected_token: str) -> bool:
    if not auth_header.lower().startswith("bearer "):
        return False
    provided = auth_header[7:].strip()
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8"))


def _gunzip_bounded(data: bytes, max_bytes: int = MAX_SYNC_PAYLOAD_BYTES) -> bytes:
    decompressed = gzip.decompress(data)
    if len(decompressed) > max_bytes:
        raise ValueError("Decompressed sync payload exceeds 50 MB limit.")
    return decompressed


def _format_ts(ts_ms: int | None) -> str:
    if not ts_ms:
        return "Never"
    try:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return str(ts_ms)


class ThorHubAuthAndCorsMiddleware:
    """Pure ASGI middleware for constant-time Bearer auth and CORS without buffering SSE."""

    _CORS_HEADERS: tuple[tuple[bytes, bytes], ...] = (
        (b"access-control-allow-origin", b"*"),
        (b"access-control-allow-methods", b"GET, POST, PUT, DELETE, OPTIONS"),
        (
            b"access-control-allow-headers",
            b"Authorization, Content-Type, Content-Encoding, Accept, Accept-Encoding, "
            b"Mcp-Session-Id, Mcp-Protocol-Version, If-None-Match",
        ),
        (
            b"access-control-expose-headers",
            b"Mcp-Session-Id, Mcp-Protocol-Version, ETag",
        ),
    )

    def __init__(self, app: ASGIApp, config: HubConfig) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        path = scope.get("path") or "/"

        if method == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": list(self._CORS_HEADERS),
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        required_token = ""
        realm = "ThorMCP-Hub"
        if path == "/mcp" or path.startswith("/mcp/") or path == "/sse" or path.startswith("/sse/") or path == "/messages" or path.startswith("/messages/"):
            required_token = self.config.bearer_token.strip()
        elif (
            path == "/api/sync"
            or path.startswith("/api/sync/")
            or path == "/api/devices"
            or path.startswith("/api/devices/")
        ):
            required_token = self.config.effective_sync_token
            realm = "ThorMCP-Hub-Sync"

        if required_token:
            headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers") or ()}
            auth_val = headers.get(b"authorization", "")
            if not _constant_time_bearer_matches(auth_val, required_token):
                body = json.dumps(
                    {"error": "Unauthorized: missing or invalid Bearer token"}
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", f'Bearer realm="{realm}"'.encode("ascii")),
                            *self._CORS_HEADERS,
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or ())
                existing_names = {name.lower() for name, _ in raw_headers}
                for name, value in self._CORS_HEADERS:
                    if name not in existing_names:
                        raw_headers.append((name, value))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


@dataclass(slots=True)
class HubAppContext:
    config: HubConfig
    db: HubDatabase
    sync_service: SyncService
    igdb_client: IgdbClient
    romm_client: RommClient
    mcp_server: MCPServer
    telemetry: TelemetryRecorder


def create_hub_app(
    config: HubConfig | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    enable_background_tasks: bool = True,
) -> tuple[ASGIApp, HubAppContext]:
    cfg = config or HubConfig.from_env()
    db = HubDatabase(cfg.db_path, journal_mode=cfg.sqlite_journal_mode)
    db.initialize()
    db.seed_static_devices(cfg.static_devices)

    sync_service = SyncService(config=cfg, db=db, http_client=http_client)
    igdb_client = IgdbClient(http_client=http_client)
    romm_client = RommClient(http_client=http_client)
    telemetry = TelemetryRecorder()

    mcp_server = create_hub_mcp_server(
        config=cfg,
        db=db,
        sync_service=sync_service,
        igdb_client=igdb_client,
        romm_client=romm_client,
        telemetry=telemetry,
    )

    transport_security = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=cfg.allowed_hosts,
        )
        if cfg.dns_rebinding_enabled
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )

    mcp_http_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=transport_security,
        host=cfg.host,
    )
    mcp_sse_app = mcp_server.sse_app(
        sse_path="/sse",
        message_path="/messages/",
        transport_security=transport_security,
        host=cfg.host,
    )

    ctx = HubAppContext(
        config=cfg,
        db=db,
        sync_service=sync_service,
        igdb_client=igdb_client,
        romm_client=romm_client,
        mcp_server=mcp_server,
        telemetry=telemetry,
    )

    async def dashboard_page(_: Request) -> Response:
        stats = await db.a_get_library_stats()
        devices = await db.a_list_devices()
        recent = telemetry.recent(15)
        device_rows_html = []
        for dev in devices:
            badge_cls = "online" if dev["is_online"] else "offline"
            badge_txt = "ONLINE" if dev["is_online"] else "OFFLINE"
            device_rows_html.append(
                f"<tr>"
                f"<td><strong>{html.escape(dev['device_name'])}</strong><br>"
                f"<span class='muted'>{html.escape(dev['device_id'])}</span></td>"
                f"<td><span class='pill {badge_cls}'>{badge_txt}</span></td>"
                f"<td>{dev['games_count']} ({dev['played_count']} saved)</td>"
                f"<td>{dev['total_storage_mb']:.1f} MB</td>"
                f"<td>{html.escape(_format_ts(dev['last_synced_at']))}</td>"
                f"<td class='mono'>{html.escape(dev['lan_mcp_url'] or 'push-only')}</td>"
                f"</tr>"
            )
        if not device_rows_html:
            device_rows_html.append(
                "<tr><td colspan='6' class='muted'>No handheld devices synced yet. "
                "Configure Home Hub Sync in ThorMCP Settings on your device.</td></tr>"
            )

        calls_html = []
        for call in recent:
            status_cls = "online" if call.success else "offline"
            calls_html.append(
                f"<li><span class='pill {status_cls}'>{'OK' if call.success else 'ERR'}</span> "
                f"<code>{html.escape(call.name)}</code> "
                f"<span class='muted'>({call.duration_ms}ms)</span> — "
                f"{html.escape(call.result_summary)}</li>"
            )
        if not calls_html:
            calls_html.append("<li class='muted'>No MCP tool calls yet.</li>")

        body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>ThorMCP-Hub</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{ background:#090b10; color:#e2e8f0; font-family:ui-sans-serif,system-ui,-apple-system,sans-serif; margin:0; padding:24px; }}
    .wrap {{ max-width:1040px; margin:0 auto; display:grid; gap:16px; }}
    .card {{ background:#111622; border:1px solid #1e293b; border-radius:12px; padding:16px 20px; }}
    h1 {{ margin:0 0 6px; font-size:22px; color:#38bdf8; }}
    h2 {{ margin:0 0 12px; font-size:14px; text-transform:uppercase; letter-spacing:.08em; color:#94a3b8; }}
    .stats {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; }}
    .stat {{ background:#0d121c; border:1px solid #1e293b; border-radius:8px; padding:12px; }}
    .stat .val {{ font-size:22px; font-weight:700; color:#38bdf8; }}
    .stat .lbl {{ font-size:12px; color:#94a3b8; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #1e293b; vertical-align:top; }}
    th {{ color:#94a3b8; font-size:12px; font-weight:600; }}
    .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; }}
    .online {{ background:#052e16; color:#34d399; border:1px solid #065f46; }}
    .offline {{ background:#2a0f18; color:#fb7185; border:1px solid #881337; }}
    .muted {{ color:#94a3b8; font-size:12px; }}
    .mono, code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; color:#7dd3fc; }}
    ul {{ margin:0; padding-left:18px; display:grid; gap:6px; font-size:13px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>ThorMCP-Hub v{html.escape(__version__)}</h1>
      <div class="muted">Multi-device offline-capable MCP server • Streamable HTTP <code>/mcp</code> • Legacy SSE <code>/sse</code> • Sync API <code>/api/sync/push</code></div>
    </div>
    <div class="card">
      <h2>Library Aggregate</h2>
      <div class="stats">
        <div class="stat"><div class="val">{stats['devices_count']}</div><div class="lbl">Synced Devices ({stats['online_devices_count']} online)</div></div>
        <div class="stat"><div class="val">{stats['total_games']}</div><div class="lbl">Total Games ({stats['played_count']} saved)</div></div>
        <div class="stat"><div class="val">{stats['platforms_count']}</div><div class="lbl">Platforms</div></div>
        <div class="stat"><div class="val">{stats['total_storage_mb']:.1f} MB</div><div class="lbl">Total Storage</div></div>
      </div>
    </div>
    <div class="card">
      <h2>Registered Devices</h2>
      <table>
        <thead><tr><th>Device</th><th>Status</th><th>Games</th><th>Storage</th><th>Last Synced</th><th>LAN MCP URL</th></tr></thead>
        <tbody>{''.join(device_rows_html)}</tbody>
      </table>
    </div>
    <div class="card">
      <h2>Recent MCP Calls</h2>
      <ul>{''.join(calls_html)}</ul>
    </div>
  </div>
</body>
</html>"""
        return HTMLResponse(body)

    async def health_endpoint(_: Request) -> Response:
        stats = await db.a_get_library_stats()
        return JSONResponse(
            {
                "status": "ok",
                "server": "ThorMCP-Hub",
                "version": __version__,
                "devices_count": stats["devices_count"],
                "online_devices_count": stats["online_devices_count"],
                "indexed_games": stats["total_games"],
                "auth_required": bool(cfg.bearer_token.strip()),
                "sync_auth_required": bool(cfg.effective_sync_token),
                "igdb_configured": cfg.is_igdb_configured,
                "romm_configured": cfg.is_romm_configured,
            }
        )

    async def sync_ping_endpoint(_: Request) -> Response:
        devices = await db.a_list_devices()
        return JSONResponse(
            {
                "status": "ok",
                "server": "ThorMCP-Hub",
                "version": __version__,
                "devices_count": len(devices),
            }
        )

    async def sync_push_endpoint(request: Request) -> Response:
        raw_body = await request.body()
        if len(raw_body) > MAX_SYNC_PAYLOAD_BYTES:
            return JSONResponse(
                {"error": "Sync payload exceeds 50 MB limit."}, status_code=413
            )
        encoding = (request.headers.get("content-encoding") or "").strip().lower()
        try:
            if encoding == "gzip":
                raw_body = _gunzip_bounded(raw_body)
            payload = SyncSnapshotPayload.model_validate_json(raw_body)
        except Exception as exc:
            return JSONResponse(
                {"error": f"Invalid sync payload: {exc}"}, status_code=400
            )
        result = await sync_service.handle_push(payload)
        return JSONResponse(result)

    async def list_devices_endpoint(_: Request) -> Response:
        devices = await db.a_list_devices()
        return JSONResponse({"count": len(devices), "devices": devices})

    async def set_device_token_endpoint(request: Request) -> Response:
        device_id = str(request.path_params.get("device_id") or "").strip()
        if not device_id:
            return JSONResponse({"error": "Missing device_id"}, status_code=400)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Expected JSON body"}, status_code=400)
        token = str(body.get("bearer_token") or "").strip() if isinstance(body, dict) else ""
        if not token:
            return JSONResponse(
                {"error": "Field 'bearer_token' must be a non-empty string"}, status_code=400
            )
        await db.a_set_device_token(device_id, token)
        return JSONResponse(
            {"status": "ok", "device_id": device_id, "token_configured": True}
        )

    async def delete_device_token_endpoint(request: Request) -> Response:
        device_id = str(request.path_params.get("device_id") or "").strip()
        if not device_id:
            return JSONResponse({"error": "Missing device_id"}, status_code=400)
        deleted = await db.a_delete_device_token(device_id)
        return JSONResponse(
            {"status": "ok", "device_id": device_id, "deleted": deleted}
        )

    app_logger = logging.getLogger("thormcp_hub.app")

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        db.initialize()
        for warning in cfg.config_warnings():
            app_logger.warning("%s", warning)
        async with mcp_server.session_manager.run():
            if enable_background_tasks:
                sync_service.start_background_tasks()
            try:
                yield
            finally:
                await sync_service.aclose()
                await igdb_client.aclose()
                await romm_client.aclose()
                db.close()

    routes = [
        Route("/", endpoint=dashboard_page, methods=["GET"]),
        Route("/health", endpoint=health_endpoint, methods=["GET"]),
        Route("/api/sync/ping", endpoint=sync_ping_endpoint, methods=["GET"]),
        Route("/api/sync/push", endpoint=sync_push_endpoint, methods=["POST"]),
        Route("/api/devices", endpoint=list_devices_endpoint, methods=["GET"]),
        Route(
            "/api/devices/{device_id:str}/token",
            endpoint=set_device_token_endpoint,
            methods=["PUT"],
        ),
        Route(
            "/api/devices/{device_id:str}/token",
            endpoint=delete_device_token_endpoint,
            methods=["DELETE"],
        ),
        *mcp_sse_app.routes,
        Mount("/", app=mcp_http_app),
    ]

    starlette_app = Starlette(routes=routes, lifespan=lifespan)
    asgi_app: ASGIApp = ThorHubAuthAndCorsMiddleware(starlette_app, cfg)
    return asgi_app, ctx
