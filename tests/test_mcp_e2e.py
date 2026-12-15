from __future__ import annotations

import json

import httpx
import pytest

from thormcp_hub.app import create_hub_app
from thormcp_hub.config import HubConfig
from thormcp_hub.models import SyncEmulator, SyncGame, SyncSnapshotPayload


def _parse_mcp_body(resp: httpx.Response) -> dict:
    text = resp.text.strip()
    if text.startswith("{"):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith("data:"):
            part = line[5:].strip()
            if part.startswith("{"):
                return json.loads(part)
    raise AssertionError(f"Unexpected MCP response: {text!r}")


@pytest.mark.asyncio
async def test_full_streamable_http_mcp_handshake_and_tools(tmp_path) -> None:
    def external_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "id.twitch.tv":
            assert request.url.query == b""
            return httpx.Response(
                200, json={"access_token": "tok123", "expires_in": 3600}
            )
        if request.url.host == "api.igdb.com":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1070,
                        "name": "Super Mario World",
                        "platforms": [{"id": 19, "name": "SNES", "abbreviation": "SNES"}],
                        "genres": [{"id": 8, "name": "Platform"}],
                        "involved_companies": [
                            {
                                "id": 1,
                                "developer": True,
                                "publisher": True,
                                "company": {"id": 70, "name": "Nintendo"},
                            }
                        ],
                    },
                    {
                        "id": 9999,
                        "name": "Chrono Trigger",
                        "platforms": [{"id": 19, "name": "SNES", "abbreviation": "SNES"}],
                    },
                ],
            )
        if request.url.host == "romm.local":
            if request.url.path == "/api/platforms":
                return httpx.Response(
                    200, json=[{"id": 1, "slug": "snes", "name": "SNES"}]
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 55,
                            "name": "Chrono Trigger",
                            "platform_id": 1,
                            "platform_slug": "snes",
                            "platform_display_name": "SNES",
                            "fs_size_bytes": 4_194_304,
                        }
                    ]
                },
            )
        # Simulated offline device on /health
        raise httpx.ConnectError("Offline", request=request)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(external_handler))
    cfg = HubConfig(
        db_path=str(tmp_path / "e2e.db"),
        bearer_token="hub-token",
        sync_token="sync-token",
        health_poll_interval_seconds=0,
        igdb_client_id="igdb-id",
        igdb_client_secret="igdb-sec",
        romm_base_url="http://romm.local",
        romm_api_token="romm-tok",
    )
    asgi_app, ctx = create_hub_app(cfg, http_client=mock_client, enable_background_tasks=False)

    # Start lifespan explicitly via ASGI lifespan events
    async with ctx.mcp_server.session_manager.run():
        ctx.db.ingest_snapshot(
            SyncSnapshotPayload(
                schema_version=1,
                device_id="thor-1",
                device_name="AYN Thor",
                app_version="0.2.0",
                lan_mcp_url="http://10.0.0.97:8765/mcp",
                auth_required=True,
                snapshot_hash="hash-1",
                synced_at=1797300000000,
                games=[
                    SyncGame(
                        device_game_id=42,
                        title="Super Mario World",
                        normalized_title="super mario world",
                        platform="snes",
                        rom_path="/ROMs/snes/SMW.sfc",
                        file_size_bytes=524_288,
                        has_save_data=True,
                        last_played_timestamp=1797200000000,
                    )
                ],
                installed_emulators=[
                    SyncEmulator(
                        package_name="com.retroarch.aarch64",
                        display_name="RetroArch",
                        version_name="1.20.0",
                        category="retroarch",
                        supported_platforms=["snes"],
                    )
                ],
            )
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi_app), base_url="http://testserver"
        ) as client:
            # Dashboard HTML works
            dash = await client.get("/")
            assert dash.status_code == 200
            assert "AYN Thor" in dash.text

            # Reject unauthenticated /mcp
            unauth = await client.post(
                "/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Host": "lan-homelab.example:8765",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert unauth.status_code == 401

            # Non-localhost Host header succeeds (DNS rebinding disabled for ALLOWED_HOSTS=*)
            mcp_headers = {
                "Authorization": "Bearer hub-token",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Host": "lan-homelab.example:8765",
            }
            init_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-mcp", "version": "1.0.0"},
                    },
                },
            )
            assert init_resp.status_code == 200
            session_id = init_resp.headers.get("mcp-session-id")
            assert session_id

            session_headers = {**mcp_headers, "Mcp-Session-Id": session_id}
            notif = await client.post(
                "/mcp",
                headers=session_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert notif.status_code in (200, 202, 204)

            # tools/list should advertise all 8 Hub tools
            tools_resp = await client.post(
                "/mcp",
                headers=session_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert tools_resp.status_code == 200
            tool_names = {
                t["name"] for t in _parse_mcp_body(tools_resp)["result"]["tools"]
            }
            assert {
                "search_local_library",
                "get_local_game_details",
                "list_installed_emulators",
                "search_external_gamedb",
                "check_romm_server",
                "launch_game_on_device",
                "list_devices",
                "sync_device_now",
            }.issubset(tool_names)

            # list_devices tool
            dev_call = await client.post(
                "/mcp",
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "list_devices", "arguments": {}},
                },
            )
            dev_json = json.loads(
                _parse_mcp_body(dev_call)["result"]["content"][0]["text"]
            )
            assert dev_json["count"] == 1
            assert dev_json["devices"][0]["device_id"] == "thor-1"

            # search_external_gamedb excludes owned SMW and marks Chrono Trigger AVAILABLE_ON_ROMM
            igdb_call = await client.post(
                "/mcp",
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "search_external_gamedb",
                        "arguments": {"query": "mario", "exclude_owned": True},
                    },
                },
            )
            igdb_json = json.loads(
                _parse_mcp_body(igdb_call)["result"]["content"][0]["text"]
            )
            assert igdb_json["excluded_owned_count"] == 1
            assert igdb_json["results"][0]["title"] == "Chrono Trigger"
            assert igdb_json["results"][0]["ownership_status"] == "AVAILABLE_ON_ROMM"

            # launch_game_on_device returns graceful device_offline when handheld unreachable
            launch_call = await client.post(
                "/mcp",
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "launch_game_on_device",
                        "arguments": {"game_id": 1},
                    },
                },
            )
            launch_json = json.loads(
                _parse_mcp_body(launch_call)["result"]["content"][0]["text"]
            )
            assert launch_json["launched"] is False
            assert launch_json["launch_method"] == "device_offline"

            # Read thor://devices resource
            res_call = await client.post(
                "/mcp",
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "resources/read",
                    "params": {"uri": "thor://devices"},
                },
            )
            res_body = _parse_mcp_body(res_call)
            devices_res = json.loads(res_body["result"]["contents"][0]["text"])
            assert devices_res["count"] == 1

            # Clean DELETE /mcp closes session
            del_resp = await client.delete(
                "/mcp",
                headers={
                    "Authorization": "Bearer hub-token",
                    "Mcp-Session-Id": session_id,
                    "Host": "lan-homelab.example:8765",
                },
            )
            assert del_resp.status_code == 200
