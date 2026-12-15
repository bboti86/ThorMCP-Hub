from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import time
from typing import Any, Callable, Awaitable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from thormcp_hub import __version__
from thormcp_hub.catalog import normalize_platform
from thormcp_hub.config import HubConfig
from thormcp_hub.db import HubDatabase, VALID_SORT_OPTIONS, _round_mb
from thormcp_hub.external import IgdbClient, RommClient
from thormcp_hub.ownership import (
    OwnedLibraryIndex,
    match_local_for_igdb,
    match_local_for_romm,
    match_romm_for_igdb,
    summarize_owned_devices,
)
from thormcp_hub.sync_service import SyncService


@dataclass(slots=True)
class CallTelemetryEntry:
    timestamp_ms: int
    name: str
    arguments_summary: str
    duration_ms: int
    success: bool
    result_summary: str


class TelemetryRecorder:
    def __init__(self, maxlen: int = 50) -> None:
        self._entries: deque[CallTelemetryEntry] = deque(maxlen=maxlen)

    def record(
        self,
        *,
        name: str,
        arguments_summary: str,
        duration_ms: int,
        success: bool,
        result_summary: str,
    ) -> None:
        self._entries.appendleft(
            CallTelemetryEntry(
                timestamp_ms=int(time.time() * 1000),
                name=name,
                arguments_summary=arguments_summary[:180],
                duration_ms=duration_ms,
                success=success,
                result_summary=result_summary[:200],
            )
        )

    def recent(self, limit: int = 25) -> list[CallTelemetryEntry]:
        return list(self._entries)[:limit]


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _game_summary_dict(game: dict[str, Any]) -> dict[str, Any]:
    size_bytes = int(game.get("file_size_bytes") or 0)
    synopsis = game.get("description")
    return {
        "game_id": game["id"],
        "device_game_id": game["device_game_id"],
        "device_id": game["device_id"],
        "device_name": game.get("device_name") or game["device_id"],
        "device_online": bool(game.get("device_online")),
        "title": game["title"],
        "platform": game["platform"],
        "rom_path": game["rom_path"],
        "file_size_bytes": size_bytes,
        "file_size_mb": _round_mb(size_bytes),
        "genre": game.get("genre"),
        "release_date": game.get("release_date"),
        "developer": game.get("developer"),
        "publisher": game.get("publisher"),
        "rating": game.get("rating"),
        "has_save_data": bool(game.get("has_save_data")),
        "last_played_timestamp": game.get("last_played_timestamp"),
        "has_manual_pdf": bool(game.get("manual_pdf_path")),
        "has_cover_art": bool(game.get("cover_art_path")),
        "metadata_source": game.get("metadata_source") or "filename",
        "synopsis": synopsis[:400] if isinstance(synopsis, str) else None,
    }


def create_hub_mcp_server(
    *,
    config: HubConfig,
    db: HubDatabase,
    sync_service: SyncService,
    igdb_client: IgdbClient,
    romm_client: RommClient,
    telemetry: TelemetryRecorder | None = None,
) -> MCPServer:
    recorder = telemetry or TelemetryRecorder()

    server = MCPServer(
        name="ThorMCP-Hub",
        version=__version__,
        instructions=(
            "ThorMCP-Hub aggregates retro game libraries, saves, disk usage, and installed emulators "
            "across multiple synced ThorMCP handheld devices, remaining queryable 24/7 even when devices "
            "are offline, and proxies live game launches and IGDB/RomM lookups."
        ),
    )

    async def _logged(
        tool_name: str,
        args_dict: dict[str, Any],
        fn: Callable[[], Awaitable[tuple[dict[str, Any], str]]],
    ) -> str:
        started = time.perf_counter()
        args_summary = json.dumps(args_dict, ensure_ascii=False, default=str)
        try:
            payload, note = await fn()
            recorder.record(
                name=tool_name,
                arguments_summary=args_summary,
                duration_ms=int((time.perf_counter() - started) * 1000),
                success=True,
                result_summary=note,
            )
            return _dump_json(payload)
        except Exception as exc:
            msg = str(exc) or exc.__class__.__name__
            recorder.record(
                name=tool_name,
                arguments_summary=args_summary,
                duration_ms=int((time.perf_counter() - started) * 1000),
                success=False,
                result_summary=msg,
            )
            raise ToolError(json.dumps({"error": msg}, ensure_ascii=False)) from exc

    async def search_local_library(
        query: str | None = None,
        platform: str | None = None,
        genre: str | None = None,
        has_save_data: bool | None = None,
        sort_by: str = "default",
        limit: int = 25,
        device_id: str | None = None,
    ) -> str:
        """Search synced retro games across all devices or a specific handheld by keyword, platform, genre, or save activity."""

        async def _run() -> tuple[dict[str, Any], str]:
            clean_query = query.strip() if query and query.strip() else None
            clean_platform = (
                normalize_platform(platform) if platform and platform.strip() else None
            )
            clean_sort = sort_by.strip().lower() if sort_by else "default"
            if clean_sort not in VALID_SORT_OPTIONS:
                clean_sort = "default"
            clamped_limit = max(1, min(100, int(limit)))
            clean_device = device_id.strip() if device_id and device_id.strip() else None

            matches = await db.a_search_games(
                query=clean_query,
                platform=clean_platform,
                genre=genre,
                has_save_data=has_save_data,
                sort_by=clean_sort,
                limit=clamped_limit,
                device_id=clean_device,
            )
            payload = {
                "count": len(matches),
                "query": clean_query,
                "platform": clean_platform,
                "device_id": clean_device,
                "sort_by": clean_sort,
                "games": [_game_summary_dict(g) for g in matches],
            }
            return payload, f"Returned {len(matches)} games"

        return await _logged(
            "search_local_library",
            {
                "query": query,
                "platform": platform,
                "genre": genre,
                "has_save_data": has_save_data,
                "sort_by": sort_by,
                "limit": limit,
                "device_id": device_id,
            },
            _run,
        )

    server.add_tool(
        search_local_library,
        name="search_local_library",
        title="Search Local Library",
        annotations=ToolAnnotations(
            title="Search Local Library",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        structured_output=False,
    )

    async def get_local_game_details(
        game_id: int | None = None,
        title: str | None = None,
        device_id: str | None = None,
    ) -> str:
        """Get full metadata, exact ROM & save disk usage, save timestamps, compatible emulators, and multi-device availability for a game."""

        async def _run() -> tuple[dict[str, Any], str]:
            clean_title = title.strip() if title and title.strip() else None
            clean_device = device_id.strip() if device_id and device_id.strip() else None
            if game_id is None and clean_title is None:
                raise ValueError("Provide either 'game_id' or 'title'.")

            if game_id is not None:
                game = await db.a_get_game_by_id(int(game_id), device_id=clean_device)
                if game is None:
                    raise LookupError("No matching local game found.")
            else:
                assert clean_title is not None
                matches = await db.a_find_games_by_title(clean_title, device_id=clean_device)
                if not matches:
                    raise LookupError("No matching local game found.")
                game = matches[0]

            compatible = await db.a_get_compatible_emulators_for_device(
                device_id=game["device_id"], platform=game["platform"]
            )
            other_copies = await db.a_find_other_device_copies(
                normalized_title=game["normalized_title"],
                platform=game["platform"],
                exclude_device_id=game["device_id"],
            )
            save_files = game.get("save_files") or []
            save_total_bytes = sum(int(sf.get("size_bytes") or 0) for sf in save_files)
            rom_bytes = int(game.get("file_size_bytes") or 0)
            total_disk_bytes = rom_bytes + save_total_bytes

            payload = {
                "game_id": game["id"],
                "device_game_id": game["device_game_id"],
                "device_id": game["device_id"],
                "device_name": game.get("device_name") or game["device_id"],
                "device_online": bool(game.get("device_online")),
                "last_synced_at": game.get("last_synced_at"),
                "title": game["title"],
                "platform": game["platform"],
                "rom_path": game["rom_path"],
                "file_size_bytes": rom_bytes,
                "file_size_mb": _round_mb(rom_bytes),
                "save_files_total_bytes": save_total_bytes,
                "total_disk_bytes": total_disk_bytes,
                "total_disk_mb": _round_mb(total_disk_bytes),
                "file_modified_at": game.get("file_modified_at"),
                "description": game.get("description"),
                "genre": game.get("genre"),
                "release_date": game.get("release_date"),
                "developer": game.get("developer"),
                "publisher": game.get("publisher"),
                "players": game.get("players"),
                "rating": game.get("rating"),
                "cover_art_path": game.get("cover_art_path"),
                "manual_pdf_path": game.get("manual_pdf_path"),
                "has_manual_pdf": bool(game.get("manual_pdf_path")),
                "has_save_data": bool(game.get("has_save_data")),
                "last_played_timestamp": game.get("last_played_timestamp"),
                "metadata_source": game.get("metadata_source") or "filename",
                "save_files": save_files,
                "compatible_emulators": [
                    {
                        "package_name": emu["package_name"],
                        "display_name": emu["display_name"],
                        "version_name": emu["version_name"],
                        "category": emu["category"],
                    }
                    for emu in compatible
                ],
                "other_device_copies": other_copies,
            }
            return payload, f"Found '{game['title']}' on {game['device_id']} ({game['platform']})"

        return await _logged(
            "get_local_game_details",
            {"game_id": game_id, "title": title, "device_id": device_id},
            _run,
        )

    server.add_tool(
        get_local_game_details,
        name="get_local_game_details",
        title="Get Local Game Details",
        annotations=ToolAnnotations(
            title="Get Local Game Details",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        structured_output=False,
    )

    async def list_installed_emulators(
        platform: str | None = None,
        device_id: str | None = None,
    ) -> str:
        """List installed standalone emulators, frontends, and RetroArch cores across synced devices (or filtered by platform/device_id)."""

        async def _run() -> tuple[dict[str, Any], str]:
            snapshot = await db.a_get_emulators_snapshot(
                platform=platform, device_id=device_id
            )
            note = (
                f"{snapshot['installed_count']} emulators, "
                f"{snapshot['retroarch_cores_count']} cores"
            )
            return snapshot, note

        return await _logged(
            "list_installed_emulators",
            {"platform": platform, "device_id": device_id},
            _run,
        )

    server.add_tool(
        list_installed_emulators,
        name="list_installed_emulators",
        title="List Installed Emulators",
        annotations=ToolAnnotations(
            title="List Installed Emulators",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        structured_output=False,
    )

    async def search_external_gamedb(
        query: str,
        platform: str | None = None,
        genre: str | None = None,
        similar_to: str | None = None,
        exclude_owned: bool = True,
        device_id: str | None = None,
    ) -> str:
        """Search IGDB API v4 and cross-check ownership across all synced handhelds (or a specific device_id) and RomM."""

        async def _run() -> tuple[dict[str, Any], str]:
            if not config.is_igdb_configured:
                raise RuntimeError(
                    "IGDB_CLIENT_ID and IGDB_CLIENT_SECRET are not configured on ThorMCP-Hub."
                )
            clean_device = device_id.strip() if device_id and device_id.strip() else None
            igdb_results = await igdb_client.search_games(
                client_id=config.igdb_client_id,
                client_secret=config.igdb_client_secret,
                query=query,
                platform=platform,
                genre=genre,
                similar_to=similar_to,
                limit=25,
            )
            owned_entries = await db.a_get_all_owned_entries(device_id=clean_device)
            owned_index = OwnedLibraryIndex(owned_entries)

            romm_results: list[dict[str, Any]] = []
            if config.is_romm_configured:
                romm_query = query.strip() or (similar_to.strip() if similar_to else "")
                try:
                    romm_results = await romm_client.search_roms(
                        config=config, query=romm_query, platform=platform, limit=50
                    )
                except Exception:
                    romm_results = []

            excluded_count = 0
            annotated: list[dict[str, Any]] = []
            for game in igdb_results:
                local_matches = match_local_for_igdb(
                    title=game["title"],
                    platform_ids=game["platform_ids"],
                    platform_names=game["platforms"],
                    owned_index=owned_index,
                )
                romm_matches = match_romm_for_igdb(
                    igdb_title=game["title"],
                    igdb_platform_ids=game["platform_ids"],
                    igdb_platform_names=game["platforms"],
                    romm_results=romm_results,
                )
                if local_matches:
                    ownership_status = "OWNED_ON_DEVICE"
                elif romm_matches:
                    ownership_status = "AVAILABLE_ON_ROMM"
                else:
                    ownership_status = "NOT_OWNED"

                if exclude_owned and ownership_status == "OWNED_ON_DEVICE":
                    excluded_count += 1
                    continue

                owned_platforms = list(dict.fromkeys(m.platform for m in local_matches))
                entry: dict[str, Any] = {
                    "igdb_id": game["igdb_id"],
                    "title": game["title"],
                    "ownership_status": ownership_status,
                    "owned_platforms": owned_platforms,
                    "owned_devices": summarize_owned_devices(local_matches),
                }
                if romm_matches:
                    entry["romm_platforms"] = list(
                        dict.fromkeys(
                            str(r.get("platform_slug") or r.get("platform_name"))
                            for r in romm_matches
                            if r.get("platform_slug") or r.get("platform_name")
                        )
                    )
                entry.update(
                    {
                        "release_date": game.get("release_date"),
                        "rating": game.get("rating"),
                        "genres": game.get("genres") or [],
                        "platforms": game.get("platforms") or [],
                        "developers": game.get("developers") or [],
                        "publishers": game.get("publishers") or [],
                        "summary": game.get("summary"),
                        "cover_url": game.get("cover_url"),
                        "igdb_url": game.get("igdb_url"),
                    }
                )
                annotated.append(entry)

            payload = {
                "query": query,
                "similar_to": similar_to,
                "device_id": clean_device,
                "exclude_owned": exclude_owned,
                "total_igdb_hits": len(igdb_results),
                "excluded_owned_count": excluded_count,
                "returned_count": len(annotated),
                "results": annotated,
            }
            return (
                payload,
                f"IGDB {len(igdb_results)} hits -> {len(annotated)} returned ({excluded_count} owned filtered)",
            )

        return await _logged(
            "search_external_gamedb",
            {
                "query": query,
                "platform": platform,
                "genre": genre,
                "similar_to": similar_to,
                "exclude_owned": exclude_owned,
                "device_id": device_id,
            },
            _run,
        )

    server.add_tool(
        search_external_gamedb,
        name="search_external_gamedb",
        title="Search External Game DB (IGDB)",
        annotations=ToolAnnotations(
            title="Search External Game DB (IGDB)",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=True,
        ),
        structured_output=False,
    )

    if config.is_romm_configured:

        async def check_romm_server(
            query: str,
            platform: str | None = None,
            device_id: str | None = None,
        ) -> str:
            """Query the self-hosted RomM server (/api/roms) and cross-reference ownership across synced devices."""

            async def _run() -> tuple[dict[str, Any], str]:
                clean_device = (
                    device_id.strip() if device_id and device_id.strip() else None
                )
                roms = await romm_client.search_roms(
                    config=config, query=query, platform=platform, limit=30
                )
                owned_index = OwnedLibraryIndex(
                    await db.a_get_all_owned_entries(device_id=clean_device)
                )
                annotated = []
                for rom in roms:
                    local_matches = match_local_for_romm(
                        rom_title=rom["title"],
                        rom_platform_slug=rom.get("platform_slug"),
                        rom_platform_name=rom.get("platform_name"),
                        owned_index=owned_index,
                    )
                    annotated.append(
                        {
                            "romm_id": rom["romm_id"],
                            "title": rom["title"],
                            "file_name": rom.get("file_name"),
                            "platform_slug": rom.get("platform_slug"),
                            "platform_name": rom.get("platform_name"),
                            "size_bytes": rom.get("size_bytes"),
                            "owned_on_device": len(local_matches) > 0,
                            "owned_platforms": list(
                                dict.fromkeys(m.platform for m in local_matches)
                            ),
                            "owned_devices": summarize_owned_devices(local_matches),
                            "summary": rom.get("summary"),
                        }
                    )
                payload = {
                    "romm_url": config.romm_base_url,
                    "device_id": clean_device,
                    "count": len(annotated),
                    "roms": annotated,
                }
                return payload, f"Found {len(annotated)} ROMs on RomM"

            return await _logged(
                "check_romm_server",
                {"query": query, "platform": platform, "device_id": device_id},
                _run,
            )

        server.add_tool(
            check_romm_server,
            name="check_romm_server",
            title="Check RomM Server",
            annotations=ToolAnnotations(
                title="Check RomM Server",
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=True,
            ),
            structured_output=False,
        )

    if config.allow_launch_proxy:

        async def launch_game_on_device(
            game_id: int,
            device_id: str | None = None,
            emulator_package: str | None = None,
        ) -> str:
            """Launch a game on its target handheld by proxying to the device's live ThorMCP server, or report device_offline gracefully."""

            async def _run() -> tuple[dict[str, Any], str]:
                clean_device = (
                    device_id.strip() if device_id and device_id.strip() else None
                )
                game = await db.a_get_game_by_id(int(game_id), device_id=clean_device)
                if game is None:
                    raise LookupError(f"Game ID {game_id} not found in hub database.")
                result = await sync_service.proxy_launch_game(
                    game=game, emulator_package=emulator_package
                )
                return result, str(result.get("message") or "Launch proxied")

            return await _logged(
                "launch_game_on_device",
                {
                    "game_id": game_id,
                    "device_id": device_id,
                    "emulator_package": emulator_package,
                },
                _run,
            )

        server.add_tool(
            launch_game_on_device,
            name="launch_game_on_device",
            title="Launch Game On Device",
            annotations=ToolAnnotations(
                title="Launch Game On Device",
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=False,
                openWorldHint=False,
            ),
            structured_output=False,
        )

    async def list_devices() -> str:
        """List all synced Android handheld devices known to ThorMCP-Hub with live online status, game counts, and storage usage."""

        async def _run() -> tuple[dict[str, Any], str]:
            devices = await db.a_list_devices()
            payload = {
                "count": len(devices),
                "online_count": sum(1 for d in devices if d["is_online"]),
                "devices": devices,
            }
            return payload, f"{len(devices)} devices ({payload['online_count']} online)"

        return await _logged("list_devices", {}, _run)

    server.add_tool(
        list_devices,
        name="list_devices",
        title="List Synced Devices",
        annotations=ToolAnnotations(
            title="List Synced Devices",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        structured_output=False,
    )

    async def sync_device_now(device_id: str | None = None) -> str:
        """Trigger an on-demand pull sync (/api/sync/snapshot) from a specific online handheld or all registered devices."""

        async def _run() -> tuple[dict[str, Any], str]:
            clean_device = device_id.strip() if device_id and device_id.strip() else None
            if clean_device is not None:
                res = await sync_service.pull_from_device(clean_device)
                return {"results": [res]}, f"Sync {clean_device}: {res.get('status')}"
            devices = await db.a_list_devices()
            results = []
            for dev in devices:
                results.append(await sync_service.pull_from_device(dev["device_id"]))
            return {"results": results}, f"Pulled {len(results)} devices"

        return await _logged("sync_device_now", {"device_id": device_id}, _run)

    server.add_tool(
        sync_device_now,
        name="sync_device_now",
        title="Sync Device Now",
        annotations=ToolAnnotations(
            title="Sync Device Now",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        structured_output=False,
    )

    @server.resource(
        "thor://library/stats",
        name="Library Statistics",
        description="Aggregate and per-device JSON statistics of indexed retro games, played vs. backlog, and storage usage.",
        mime_type="application/json",
    )
    async def resource_library_stats() -> str:
        started = time.perf_counter()
        stats = await db.a_get_library_stats()
        recorder.record(
            name="resource:thor://library/stats",
            arguments_summary="read",
            duration_ms=int((time.perf_counter() - started) * 1000),
            success=True,
            result_summary=f"{stats['total_games']} games across {stats['devices_count']} devices",
        )
        return _dump_json(stats)

    @server.resource(
        "thor://emulators/installed",
        name="Installed Emulators Snapshot",
        description="Snapshot JSON of installed emulators, frontends, and RetroArch cores across synced devices.",
        mime_type="application/json",
    )
    async def resource_installed_emulators() -> str:
        started = time.perf_counter()
        snap = await db.a_get_emulators_snapshot()
        recorder.record(
            name="resource:thor://emulators/installed",
            arguments_summary="read",
            duration_ms=int((time.perf_counter() - started) * 1000),
            success=True,
            result_summary=(
                f"{snap['installed_count']} emulators, {snap['retroarch_cores_count']} cores"
            ),
        )
        return _dump_json(snap)

    @server.resource(
        "thor://devices",
        name="Synced Devices Registry",
        description="Status JSON of all registered handheld devices and recent sync activity.",
        mime_type="application/json",
    )
    async def resource_devices() -> str:
        started = time.perf_counter()
        devices = await db.a_list_devices()
        history = await db.a_get_recent_sync_history(limit=20)
        payload = {
            "count": len(devices),
            "online_count": sum(1 for d in devices if d["is_online"]),
            "devices": devices,
            "recent_sync_history": history,
        }
        recorder.record(
            name="resource:thor://devices",
            arguments_summary="read",
            duration_ms=int((time.perf_counter() - started) * 1000),
            success=True,
            result_summary=f"{len(devices)} devices ({payload['online_count']} online)",
        )
        return _dump_json(payload)

    return server
