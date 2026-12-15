from __future__ import annotations

import logging
from urllib.parse import parse_qs

import httpx
import pytest

from thormcp_hub.app import create_hub_app
from thormcp_hub.config import HubConfig, StaticDeviceConfig
from thormcp_hub.db import HubDatabase
from thormcp_hub.external import IgdbClient
from thormcp_hub.main import HealthAccessLogFilter, configure_logging


@pytest.mark.asyncio
async def test_igdb_oauth_sends_credentials_in_post_body_not_url() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.twitch.tv":
            captured["query"] = request.url.query
            captured["content_type"] = request.headers.get("content-type", "")
            captured["body"] = parse_qs(request.content.decode("utf-8"))
            return httpx.Response(
                200, json={"access_token": "tok-body-only", "expires_in": 3600}
            )
        return httpx.Response(200, json=[])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    igdb = IgdbClient(http_client=client)
    try:
        results = await igdb.search_games(
            client_id="my-twitch-id",
            client_secret="super-secret-value",
            query="Mario",
        )
        assert results == []
    finally:
        await client.aclose()

    assert captured["query"] == b""
    assert "application/x-www-form-urlencoded" in str(captured["content_type"])
    assert captured["body"] == {
        "client_id": ["my-twitch-id"],
        "client_secret": ["super-secret-value"],
        "grant_type": ["client_credentials"],
    }


@pytest.mark.asyncio
async def test_live_device_token_api_auth_precedence_and_deletion(tmp_path) -> None:
    seen_auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "0.2.0"})
        if request.url.path == "/api/sync/snapshot":
            seen_auth_headers.append(request.headers.get("authorization"))
            if request.headers.get("authorization") != "Bearer rotated-live-token":
                return httpx.Response(401, json={"error": "Unauthorized"})
            return httpx.Response(304)
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = HubConfig(
        db_path=str(tmp_path / "tokens.db"),
        bearer_token="mcp-tok",
        sync_token="sync-tok",
        health_poll_interval_seconds=0,
        device_tokens={"thor-1": "stale-env-token"},
        static_devices=[
            StaticDeviceConfig(
                device_id="thor-1",
                device_name="AYN Thor",
                lan_mcp_url="http://10.0.0.97:8765/mcp",
            )
        ],
    )
    asgi_app, ctx = create_hub_app(
        cfg, http_client=mock_http, enable_background_tasks=False
    )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi_app), base_url="http://testserver"
        ) as client:
            # 1. Unauthenticated /api/devices/thor-1/token PUT/DELETE -> 401
            unauth_put = await client.put(
                "/api/devices/thor-1/token",
                json={"bearer_token": "rotated-live-token"},
            )
            assert unauth_put.status_code == 401

            # 2. Invalid empty token rejected cleanly
            bad_put = await client.put(
                "/api/devices/thor-1/token",
                headers={"Authorization": "Bearer sync-tok"},
                json={"bearer_token": "   "},
            )
            assert bad_put.status_code == 400

            # 3. Valid PUT stores token without echoing secret in response
            ok_put = await client.put(
                "/api/devices/thor-1/token",
                headers={"Authorization": "Bearer sync-tok"},
                json={"bearer_token": "rotated-live-token"},
            )
            assert ok_put.status_code == 200
            put_json = ok_put.json()
            assert put_json == {
                "status": "ok",
                "device_id": "thor-1",
                "token_configured": True,
            }
            assert "rotated-live-token" not in ok_put.text

            # 4. Pull uses DB token in-flight without restarting server
            pull_ok = await ctx.sync_service.pull_from_device("thor-1")
            assert pull_ok["status"] == "unchanged"
            assert seen_auth_headers[-1] == "Bearer rotated-live-token"

            # 5. DELETE removes DB override so pull falls back to env token
            del_resp = await client.delete(
                "/api/devices/thor-1/token",
                headers={"Authorization": "Bearer sync-tok"},
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["deleted"] is True

            pull_fallback = await ctx.sync_service.pull_from_device("thor-1")
            assert pull_fallback["status"] == "error"
            assert seen_auth_headers[-1] == "Bearer stale-env-token"
    finally:
        await mock_http.aclose()
        ctx.db.close()


def test_sqlite_journal_mode_env_validation_and_warnings(tmp_path) -> None:
    cfg = HubConfig.from_env(
        {
            "HUB_SQLITE_JOURNAL_MODE": "delete",
            "LOG_LEVEL": "warning",
            "ROMM_BASE_URL": "http://romm.home",
            "IGDB_CLIENT_ID": "only-id",
            "HUB_HOST": "0.0.0.0",
        }
    )
    assert cfg.sqlite_journal_mode == "DELETE"
    assert cfg.log_level == "WARNING"
    warnings = cfg.config_warnings()
    assert any("ROMM_BASE_URL" in w for w in warnings)
    assert any("Partial IGDB config" in w for w in warnings)
    assert any("HUB_BEARER_TOKEN is empty" in w for w in warnings)

    db = HubDatabase(str(tmp_path / "nfs.db"), journal_mode=cfg.sqlite_journal_mode)
    db.initialize()
    try:
        mode = db._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).upper() == "DELETE"
    finally:
        db.close()

    # Invalid mode falls back cleanly to WAL
    bad_cfg = HubConfig.from_env({"HUB_SQLITE_JOURNAL_MODE": "INVALID;DROP TABLE"})
    assert bad_cfg.sqlite_journal_mode == "WAL"


def test_health_access_log_filter_and_state_change_health_logging(
    tmp_path, caplog
) -> None:
    flt = HealthAccessLogFilter()
    rec_health_200 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '127.0.0.1:43210 - "GET /health HTTP/1.1" 200',
        (),
        None,
    )
    rec_health_500 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '127.0.0.1:43210 - "GET /health HTTP/1.1" 500',
        (),
        None,
    )
    rec_mcp_200 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '10.0.0.2:12345 - "POST /mcp HTTP/1.1" 200',
        (),
        None,
    )
    assert flt.filter(rec_health_200) is False
    assert flt.filter(rec_health_500) is True
    assert flt.filter(rec_mcp_200) is True

    configure_logging("INFO")
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


@pytest.mark.asyncio
async def test_poll_device_health_logs_only_state_changes(tmp_path, caplog) -> None:
    online = {"val": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if online["val"]:
            return httpx.Response(200, json={"status": "ok", "version": "0.2.0"})
        raise httpx.ConnectError("Connection refused", request=request)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = HubConfig(
        db_path=str(tmp_path / "poll.db"),
        health_poll_interval_seconds=0,
        static_devices=[
            StaticDeviceConfig(
                device_id="thor-1",
                device_name="AYN Thor",
                lan_mcp_url="http://10.0.0.97:8765/mcp",
            )
        ],
    )
    _, ctx = create_hub_app(cfg, http_client=mock_http, enable_background_tasks=False)
    try:
        with caplog.at_level(logging.INFO, logger="thormcp_hub.sync"):
            # Initial transition offline -> online logs INFO
            await ctx.sync_service.poll_all_devices_health()
            assert any("is now ONLINE" in rec.message for rec in caplog.records)

            # Repeat steady-state online poll emits NO INFO logs
            caplog.clear()
            await ctx.sync_service.poll_all_devices_health()
            assert [r for r in caplog.records if r.levelno >= logging.INFO] == []

            # Transition online -> offline logs INFO
            online["val"] = False
            await ctx.sync_service.poll_all_devices_health()
            assert any("went OFFLINE" in rec.message for rec in caplog.records)
    finally:
        await mock_http.aclose()
        ctx.db.close()
