from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any

import httpx

from thormcp_hub.config import HubConfig
from thormcp_hub.db import HubDatabase
from thormcp_hub.models import SyncSnapshotPayload

logger = logging.getLogger("thormcp_hub.sync")


def mcp_url_to_base_url(lan_mcp_url: str | None) -> str | None:
    if not lan_mcp_url or not lan_mcp_url.strip():
        return None
    url = lan_mcp_url.strip().rstrip("/")
    for suffix in ("/mcp", "/sse"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def _parse_mcp_http_payload(response: httpx.Response) -> dict[str, Any]:
    text = response.text.strip()
    if text.startswith("{"):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith("data:"):
            candidate = line[5:].strip()
            if candidate.startswith("{"):
                return json.loads(candidate)
    raise ValueError(f"Unexpected MCP response payload: {text[:240]}")


class SyncService:
    def __init__(
        self,
        *,
        config: HubConfig,
        db: HubDatabase,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=15.0)
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._stop_event = asyncio.Event()

    async def aclose(self) -> None:
        await self.stop_background_tasks()
        if self._owns_client:
            await self._client.aclose()

    def start_background_tasks(self) -> None:
        if self._bg_tasks:
            return
        self._stop_event.clear()
        if self.config.health_poll_interval_seconds > 0:
            self._bg_tasks.append(asyncio.create_task(self._health_poll_loop()))
        if self.config.pull_sync_interval_seconds > 0:
            self._bg_tasks.append(asyncio.create_task(self._pull_sync_loop()))

    async def stop_background_tasks(self) -> None:
        if not self._bg_tasks:
            return
        self._stop_event.set()
        for task in self._bg_tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._bg_tasks.clear()

    async def _health_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=float(self.config.health_poll_interval_seconds),
                )
                break
            except asyncio.TimeoutError:
                await self.poll_all_devices_health()

    async def _pull_sync_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=float(self.config.pull_sync_interval_seconds),
                )
                break
            except asyncio.TimeoutError:
                devices = await self.db.a_list_devices()
                for dev in devices:
                    if dev.get("lan_mcp_url"):
                        await self.pull_from_device(dev["device_id"])

    async def _resolve_device_token(self, device_id: str) -> str:
        db_token = await self.db.a_get_device_token(device_id)
        if db_token:
            return db_token
        return self.config.token_for_device(device_id)

    async def handle_push(self, payload: SyncSnapshotPayload) -> dict[str, Any]:
        return await self.db.a_ingest_snapshot(payload, direction="push", mark_online=True)

    async def poll_device_health(self, device: dict[str, Any]) -> dict[str, Any]:
        device_id = str(device["device_id"])
        was_online = bool(device.get("is_online"))
        base_url = mcp_url_to_base_url(device.get("lan_mcp_url"))
        if not base_url:
            await self.db.a_update_device_health(
                device_id, is_online=False, error="No lan_mcp_url recorded"
            )
            if was_online:
                logger.info("Device '%s' marked OFFLINE (no lan_mcp_url)", device_id)
            else:
                logger.debug("Device '%s' health check skipped (no lan_mcp_url)", device_id)
            return {"device_id": device_id, "is_online": False, "error": "No lan_mcp_url"}
        try:
            resp = await self._client.get(f"{base_url}/health", timeout=3.0)
            if resp.status_code == 200:
                body = resp.json()
                app_version = body.get("version") if isinstance(body, dict) else None
                await self.db.a_update_device_health(
                    device_id, is_online=True, error=None, app_version=app_version
                )
                if not was_online:
                    logger.info("Device '%s' is now ONLINE (%s)", device_id, base_url)
                else:
                    logger.debug("Device '%s' health check OK", device_id)
                return {"device_id": device_id, "is_online": True, "health": body}
            err = f"HTTP {resp.status_code}"
            await self.db.a_update_device_health(device_id, is_online=False, error=err)
            if was_online:
                logger.info("Device '%s' went OFFLINE (%s)", device_id, err)
            else:
                logger.debug("Device '%s' still OFFLINE (%s)", device_id, err)
            return {"device_id": device_id, "is_online": False, "error": err}
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            await self.db.a_update_device_health(device_id, is_online=False, error=err[:300])
            if was_online:
                logger.info("Device '%s' went OFFLINE (%s)", device_id, err[:160])
            else:
                logger.debug("Device '%s' still OFFLINE (%s)", device_id, err[:160])
            return {"device_id": device_id, "is_online": False, "error": err[:300]}

    async def poll_all_devices_health(self) -> list[dict[str, Any]]:
        devices = await self.db.a_list_devices()
        if not devices:
            return []
        results = await asyncio.gather(
            *(self.poll_device_health(dev) for dev in devices),
            return_exceptions=False,
        )
        return list(results)

    async def pull_from_device(self, device_id: str) -> dict[str, Any]:
        device = await self.db.a_get_device(device_id)
        if device is None:
            return {"device_id": device_id, "status": "error", "error": "Unknown device_id"}

        base_url = mcp_url_to_base_url(device.get("lan_mcp_url"))
        if not base_url:
            err = "Device has no lan_mcp_url configured"
            await self.db.a_record_sync_error(device_id, "pull", err)
            return {"device_id": device_id, "status": "error", "error": err}

        headers: dict[str, str] = {"Accept-Encoding": "gzip"}
        last_hash = device.get("last_snapshot_hash")
        if last_hash:
            headers["If-None-Match"] = f'"{last_hash}"'
        dev_token = await self._resolve_device_token(device_id)
        if dev_token:
            headers["Authorization"] = f"Bearer {dev_token}"

        try:
            resp = await self._client.get(
                f"{base_url}/api/sync/snapshot", headers=headers, timeout=20.0
            )
            if resp.status_code == 304:
                await self.db.a_update_device_health(device_id, is_online=True, error=None)
                return {
                    "device_id": device_id,
                    "status": "unchanged",
                    "snapshot_hash": last_hash,
                    "games_count": device.get("games_count", 0),
                }
            if resp.status_code == 401:
                err = (
                    "Device rejected sync request (401 Unauthorized). "
                    "Set token via DEVICE_TOKENS_JSON or PUT /api/devices/<id>/token."
                )
                await self.db.a_record_sync_error(device_id, "pull", err)
                return {"device_id": device_id, "status": "error", "error": err}
            if resp.status_code != 200:
                err = f"Device snapshot endpoint returned HTTP {resp.status_code}: {resp.text[:200]}"
                await self.db.a_record_sync_error(device_id, "pull", err)
                return {"device_id": device_id, "status": "error", "error": err}

            payload = SyncSnapshotPayload.model_validate(resp.json())
            return await self.db.a_ingest_snapshot(payload, direction="pull", mark_online=True)
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            await self.db.a_update_device_health(device_id, is_online=False, error=err[:300])
            await self.db.a_record_sync_error(device_id, "pull", err[:300])
            return {"device_id": device_id, "status": "offline", "error": err[:300]}

    async def proxy_launch_game(
        self,
        *,
        game: dict[str, Any],
        emulator_package: str | None = None,
    ) -> dict[str, Any]:
        device_id = str(game["device_id"])
        device_name = str(game.get("device_name") or device_id)
        device_game_id = int(game["device_game_id"])
        hub_game_id = int(game["id"])
        device = await self.db.a_get_device(device_id)
        lan_mcp_url = (device or {}).get("lan_mcp_url") or game.get("lan_mcp_url")
        last_seen_at = (device or {}).get("last_seen_at")
        base_url = mcp_url_to_base_url(lan_mcp_url)

        if not lan_mcp_url or not base_url:
            return {
                "launched": False,
                "game_id": hub_game_id,
                "device_game_id": device_game_id,
                "device_id": device_id,
                "device_name": device_name,
                "game_title": game["title"],
                "rom_path": game["rom_path"],
                "launch_method": "device_offline",
                "last_seen_at": last_seen_at,
                "message": (
                    f"Device '{device_name}' ({device_id}) has no LAN MCP URL registered; "
                    "cannot launch game remotely."
                ),
            }

        health = await self.poll_device_health(
            device or {"device_id": device_id, "lan_mcp_url": lan_mcp_url}
        )
        if not health.get("is_online"):
            return {
                "launched": False,
                "game_id": hub_game_id,
                "device_game_id": device_game_id,
                "device_id": device_id,
                "device_name": device_name,
                "game_title": game["title"],
                "rom_path": game["rom_path"],
                "launch_method": "device_offline",
                "last_seen_at": last_seen_at,
                "message": (
                    f"Device '{device_name}' ({device_id}) is currently offline or unreachable "
                    f"({health.get('error', 'unreachable')}). Turn on ThorMCP on the handheld to launch."
                ),
            }

        mcp_endpoint = lan_mcp_url.rstrip("/")
        if not mcp_endpoint.endswith("/mcp"):
            mcp_endpoint = f"{base_url}/mcp"

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        dev_token = await self._resolve_device_token(device_id)
        if dev_token:
            headers["Authorization"] = f"Bearer {dev_token}"

        session_id: str | None = None
        try:
            init_resp = await self._client.post(
                mcp_endpoint,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "ThorMCP-Hub", "version": "0.1.0"},
                    },
                },
                timeout=10.0,
            )
            if init_resp.status_code == 401:
                return {
                    "launched": False,
                    "game_id": hub_game_id,
                    "device_game_id": device_game_id,
                    "device_id": device_id,
                    "device_name": device_name,
                    "game_title": game["title"],
                    "rom_path": game["rom_path"],
                    "launch_method": "device_auth_error",
                    "last_seen_at": last_seen_at,
                    "message": (
                        f"Device '{device_name}' rejected launch proxy with 401 Unauthorized. "
                        "Configure DEVICE_TOKENS_JSON on ThorMCP-Hub."
                    ),
                }
            if init_resp.status_code >= 400:
                raise RuntimeError(
                    f"Handheld MCP initialize failed ({init_resp.status_code}): {init_resp.text[:200]}"
                )

            session_id = init_resp.headers.get("Mcp-Session-Id") or init_resp.headers.get(
                "mcp-session-id"
            )
            session_headers = dict(headers)
            if session_id:
                session_headers["Mcp-Session-Id"] = session_id

            await self._client.post(
                mcp_endpoint,
                headers=session_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                timeout=5.0,
            )

            arguments: dict[str, Any] = {"game_id": device_game_id}
            if emulator_package and emulator_package.strip():
                arguments["emulator_package"] = emulator_package.strip()

            call_resp = await self._client.post(
                mcp_endpoint,
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "launch_game_on_device", "arguments": arguments},
                },
                timeout=15.0,
            )
            if call_resp.status_code >= 400:
                raise RuntimeError(
                    f"Handheld MCP tools/call failed ({call_resp.status_code}): {call_resp.text[:200]}"
                )
            rpc = _parse_mcp_http_payload(call_resp)
            if rpc.get("error"):
                raise RuntimeError(f"Handheld MCP error: {rpc['error']}")

            result = rpc.get("result") or {}
            content_list = result.get("content") or []
            text_payload = content_list[0].get("text") if content_list else None
            if text_payload and text_payload.strip().startswith("{"):
                parsed_result = json.loads(text_payload)
                parsed_result.setdefault("device_id", device_id)
                parsed_result.setdefault("device_name", device_name)
                parsed_result.setdefault("device_game_id", device_game_id)
                parsed_result["hub_game_id"] = hub_game_id
                return parsed_result

            return {
                "launched": not bool(result.get("isError")),
                "game_id": hub_game_id,
                "device_game_id": device_game_id,
                "device_id": device_id,
                "device_name": device_name,
                "game_title": game["title"],
                "rom_path": game["rom_path"],
                "launch_method": "proxy",
                "message": text_payload or "Forwarded launch request to device.",
            }
        finally:
            if session_id:
                with contextlib.suppress(Exception):
                    del_headers = {k: v for k, v in headers.items() if k != "Content-Type"}
                    del_headers["Mcp-Session-Id"] = session_id
                    await self._client.delete(mcp_endpoint, headers=del_headers, timeout=3.0)
