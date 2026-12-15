from __future__ import annotations

import gzip
import json

import httpx
import pytest

from thormcp_hub.app import create_hub_app
from thormcp_hub.config import HubConfig, StaticDeviceConfig
from thormcp_hub.models import SyncGame, SyncSnapshotPayload


def _make_snapshot_dict(*, device_id: str = "thor-1", hash_val: str = "h1") -> dict:
    return SyncSnapshotPayload(
        schema_version=1,
        device_id=device_id,
        device_name="AYN Thor",
        app_version="0.2.0",
        lan_mcp_url="http://10.0.0.97:8765/mcp",
        auth_required=True,
        snapshot_hash=hash_val,
        synced_at=1797300000000,
        games=[
            SyncGame(
                device_game_id=2852,
                title="Super Mario World",
                normalized_title="super mario world",
                platform="snes",
                rom_path="/ROMs/snes/Super Mario World (USA).sfc",
                file_size_bytes=524_288,
            )
        ],
    ).model_dump()


@pytest.mark.asyncio
async def test_push_gzip_auth_and_pull_etag_and_launch_proxy(tmp_path) -> None:
    calls: list[str] = []
    state = {"etag_hit": False, "handheld_online": True}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if not state["handheld_online"]:
            raise httpx.ConnectError("Device asleep", request=request)

        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={"status": "ok", "version": "0.2.0", "indexed_games": 1},
            )
        if request.url.path == "/api/sync/snapshot":
            assert request.headers.get("authorization") == "Bearer handheld-secret"
            if request.headers.get("if-none-match") == '"h1"':
                state["etag_hit"] = True
                return httpx.Response(304)
            snap = _make_snapshot_dict(device_id="thor-1", hash_val="h2")
            return httpx.Response(200, json=snap, headers={"ETag": '"h2"'})
        if request.url.path == "/mcp" and request.method == "POST":
            assert request.headers.get("authorization") == "Bearer handheld-secret"
            rpc = json.loads(request.content.decode("utf-8"))
            if rpc["method"] == "initialize":
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": rpc["id"], "result": {}},
                    headers={"Mcp-Session-Id": "sess-123"},
                )
            if rpc["method"] == "notifications/initialized":
                return httpx.Response(202)
            if rpc["method"] == "tools/call":
                assert rpc["params"]["arguments"]["game_id"] == 2852
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": rpc["id"],
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {
                                            "launched": True,
                                            "game_id": 2852,
                                            "game_title": "Super Mario World",
                                            "launch_method": "RetroActivityFuture",
                                            "message": "Launched cleanly on AYN Thor",
                                        }
                                    ),
                                }
                            ]
                        },
                    },
                )
        if request.url.path == "/mcp" and request.method == "DELETE":
            assert request.headers.get("mcp-session-id") == "sess-123"
            return httpx.Response(200)
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = HubConfig(
        db_path=str(tmp_path / "hub.db"),
        bearer_token="mcp-secret",
        sync_token="sync-secret",
        health_poll_interval_seconds=0,
        device_tokens={"thor-1": "handheld-secret"},
        static_devices=[
            StaticDeviceConfig(
                device_id="thor-1",
                device_name="AYN Thor",
                lan_mcp_url="http://10.0.0.97:8765/mcp",
            )
        ],
    )
    asgi_app, ctx = create_hub_app(cfg, http_client=mock_http, enable_background_tasks=False)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi_app), base_url="http://testserver"
    ) as client:
        # 1. Auth guards on /api/sync/* and /health unauthenticated
        h = await client.get("/health")
        assert h.status_code == 200
        assert h.json()["devices_count"] == 1

        unauth_ping = await client.get("/api/sync/ping")
        assert unauth_ping.status_code == 401

        auth_ping = await client.get(
            "/api/sync/ping", headers={"Authorization": "Bearer sync-secret"}
        )
        assert auth_ping.status_code == 200
        assert auth_ping.json()["status"] == "ok"

        # 2. Gzip push works with sync-secret
        gz_payload = gzip.compress(json.dumps(_make_snapshot_dict()).encode("utf-8"))
        push_resp = await client.post(
            "/api/sync/push",
            headers={
                "Authorization": "Bearer sync-secret",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
            content=gz_payload,
        )
        assert push_resp.status_code == 200
        assert push_resp.json()["status"] == "updated"

        # 3. Pull honors ETag 304 when hash matches
        pull_res = await ctx.sync_service.pull_from_device("thor-1")
        assert pull_res["status"] == "unchanged"
        assert state["etag_hit"] is True

        # 4. Proxy launch succeeds when device online and closes session
        game = ctx.db.search_games(query="Super Mario World", device_id="thor-1")[0]
        launch_ok = await ctx.sync_service.proxy_launch_game(game=game)
        assert launch_ok["launched"] is True
        assert launch_ok["launch_method"] == "RetroActivityFuture"
        assert "DELETE /mcp" in calls

        # 5. Offline handheld returns clean device_offline without error
        state["handheld_online"] = False
        launch_off = await ctx.sync_service.proxy_launch_game(game=game)
        assert launch_off["launched"] is False
        assert launch_off["launch_method"] == "device_offline"
        assert launch_off["device_id"] == "thor-1"
