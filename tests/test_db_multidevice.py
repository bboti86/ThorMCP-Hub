from __future__ import annotations

from thormcp_hub.db import HubDatabase
from thormcp_hub.models import (
    SyncEmulator,
    SyncGame,
    SyncRetroArchCore,
    SyncSaveFile,
    SyncSnapshotPayload,
)


def _sample_payload(
    *,
    device_id: str,
    device_name: str,
    snapshot_hash: str,
    lan_mcp_url: str,
    games: list[SyncGame],
    emulators: list[SyncEmulator] | None = None,
    cores: list[SyncRetroArchCore] | None = None,
) -> SyncSnapshotPayload:
    return SyncSnapshotPayload(
        schema_version=1,
        device_id=device_id,
        device_name=device_name,
        app_version="0.2.0",
        lan_mcp_url=lan_mcp_url,
        auth_required=True,
        snapshot_hash=snapshot_hash,
        synced_at=1797300000000,
        retroarch_base_path="/storage/emulated/0/RetroArch",
        games=games,
        installed_emulators=emulators or [],
        retroarch_cores=cores or [],
    )


def test_multidevice_ingest_stability_dedup_and_search(tmp_path) -> None:
    db = HubDatabase(str(tmp_path / "hub.db"))
    db.initialize()
    try:
        thor_games = [
            SyncGame(
                device_game_id=101,
                title="Super Mario World",
                normalized_title="super mario world",
                platform="snes",
                rom_path="/roms/snes/Super Mario World (USA).sfc",
                file_size_bytes=524_288,
                has_save_data=True,
                save_files=[
                    SyncSaveFile(
                        path="/saves/Snes9x/Super Mario World.srm",
                        type="sram",
                        modified_at=1797200000000,
                        size_bytes=8192,
                    )
                ],
                last_played_timestamp=1797200000000,
            ),
            SyncGame(
                device_game_id=102,
                title="Puyo Puyo CD Tsuu",
                normalized_title="puyo puyo cd tsuu",
                platform="pcenginecd",
                rom_path="/roms/pcenginecd/Puyo Puyo CD Tsuu (Japan).chd",
                file_size_bytes=450_000_000,
            ),
        ]
        thor_emus = [
            SyncEmulator(
                package_name="com.retroarch.aarch64",
                display_name="RetroArch (AArch64)",
                version_name="1.20.0",
                version_code=12000,
                category="retroarch",
                supported_platforms=["snes", "gb"],
            ),
            SyncEmulator(
                package_name="com.retrohrai.launcher",
                display_name="RetroHrai!",
                version_name="1.0",
                version_code=10,
                category="launcher",
                supported_platforms=[],
            ),
        ]
        thor_cores = [
            SyncRetroArchCore(
                core_name="Geargrafx",
                file_name="geargrafx_libretro_android.so",
                path="/RetroArch/saves/Geargrafx",
                source="saves",
                supported_platforms=["pcengine", "pcenginecd"],
            )
        ]

        r1 = db.ingest_snapshot(
            _sample_payload(
                device_id="thor-1",
                device_name="AYN Thor",
                snapshot_hash="hash-thor-v1",
                lan_mcp_url="http://10.0.0.97:8765/mcp",
                games=thor_games,
                emulators=thor_emus,
                cores=thor_cores,
            )
        )
        assert r1["status"] == "updated"
        assert r1["games_count"] == 2

        odin_games = [
            SyncGame(
                device_game_id=7,
                title="Super Mario World",
                normalized_title="super mario world",
                platform="snes",
                rom_path="/sd/ROMs/snes/Super Mario World (USA).sfc",
                file_size_bytes=524_288,
            ),
            SyncGame(
                device_game_id=8,
                title="Metroid Prime",
                normalized_title="metroid prime",
                platform="gc",
                rom_path="/sd/ROMs/gc/Metroid Prime.rvz",
                file_size_bytes=1_200_000_000,
            ),
        ]
        r2 = db.ingest_snapshot(
            _sample_payload(
                device_id="odin-2",
                device_name="Odin 2",
                snapshot_hash="hash-odin-v1",
                lan_mcp_url="http://10.0.0.98:8765/mcp",
                games=odin_games,
            )
        )
        assert r2["status"] == "updated"

        # Aggregate stats across both devices.
        stats = db.get_library_stats()
        assert stats["devices_count"] == 2
        assert stats["total_games"] == 4
        assert stats["played_count"] == 1
        assert len(stats["devices"]) == 2

        # Search across all devices vs single device.
        mario_all = db.search_games(query="mario")
        assert len(mario_all) == 2
        assert {g["device_id"] for g in mario_all} == {"thor-1", "odin-2"}

        mario_odin = db.search_games(query="mario", device_id="odin-2")
        assert len(mario_odin) == 1
        assert mario_odin[0]["device_name"] == "Odin 2"

        # Punctuation FTS & size_desc sorting.
        sized = db.search_games(sort_by="size_desc", limit=10)
        assert [g["title"] for g in sized[:2]] == ["Metroid Prime", "Puyo Puyo CD Tsuu"]
        assert len(db.search_games(query="mario's: super-mario!")) == 2
        assert len(db.search_games(query="puyo: puyo-cd")) == 1
        assert db.search_games(query="zelda's: nonexistent!") == []

        # Platform filter excludes launchers and includes RetroArch via detected core!
        pcecd_emus = db.get_emulators_snapshot(platform="pcenginecd", device_id="thor-1")
        assert [e["package_name"] for e in pcecd_emus["installed_emulators"]] == [
            "com.retroarch.aarch64"
        ]
        all_emus = db.get_emulators_snapshot(device_id="thor-1")
        assert any(e["category"] == "launcher" for e in all_emus["installed_emulators"])

        # Snapshot hash deduplication skips rewrite while updating lan_mcp_url.
        thor_smw_before = db.search_games(query="Super Mario World", device_id="thor-1")[0]
        dedup_res = db.ingest_snapshot(
            _sample_payload(
                device_id="thor-1",
                device_name="AYN Thor Renamed",
                snapshot_hash="hash-thor-v1",
                lan_mcp_url="http://10.0.0.199:8765/mcp",
                games=thor_games,
                emulators=thor_emus,
                cores=thor_cores,
            )
        )
        assert dedup_res["status"] == "unchanged"
        thor_dev = db.get_device("thor-1")
        assert thor_dev is not None
        assert thor_dev["device_name"] == "AYN Thor Renamed"
        assert thor_dev["lan_mcp_url"] == "http://10.0.0.199:8765/mcp"

        # Hub ID stays stable when a ROM remains across library updates.
        updated_thor_games = [thor_games[0]]
        db.ingest_snapshot(
            _sample_payload(
                device_id="thor-1",
                device_name="AYN Thor Renamed",
                snapshot_hash="hash-thor-v2",
                lan_mcp_url="http://10.0.0.199:8765/mcp",
                games=updated_thor_games,
                emulators=thor_emus,
                cores=thor_cores,
            )
        )
        thor_smw_after = db.search_games(query="Super Mario World", device_id="thor-1")[0]
        assert thor_smw_after["id"] == thor_smw_before["id"]
        assert db.search_games(query="Puyo", device_id="thor-1") == []
    finally:
        db.close()
