from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator

from thormcp_hub.catalog import FtsQuerySanitizer, RomFilenameNormalizer, normalize_platform
from thormcp_hub.config import StaticDeviceConfig, VALID_SQLITE_JOURNAL_MODES
from thormcp_hub.models import SyncSnapshotPayload
from thormcp_hub.ownership import OwnedEntry

VALID_SORT_OPTIONS = frozenset({"default", "size_desc", "size_asc", "title", "last_played"})

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    device_name TEXT NOT NULL,
    app_version TEXT NOT NULL DEFAULT '',
    lan_mcp_url TEXT,
    auth_required INTEGER NOT NULL DEFAULT 0,
    retroarch_base_path TEXT,
    last_snapshot_hash TEXT,
    last_synced_at INTEGER,
    last_seen_at INTEGER,
    is_online INTEGER NOT NULL DEFAULT 0,
    last_health_error TEXT,
    games_count INTEGER NOT NULL DEFAULT 0,
    played_count INTEGER NOT NULL DEFAULT 0,
    total_storage_bytes INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    device_game_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    platform TEXT NOT NULL,
    rom_path TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL DEFAULT 0,
    file_modified_at INTEGER NOT NULL DEFAULT 0,
    description TEXT,
    genre TEXT,
    release_date TEXT,
    developer TEXT,
    publisher TEXT,
    players TEXT,
    rating REAL,
    cover_art_path TEXT,
    manual_pdf_path TEXT,
    has_save_data INTEGER NOT NULL DEFAULT 0,
    save_files_json TEXT NOT NULL DEFAULT '[]',
    last_played_timestamp INTEGER,
    metadata_source TEXT NOT NULL DEFAULT 'filename',
    UNIQUE(device_id, rom_path)
);

CREATE INDEX IF NOT EXISTS idx_games_device ON games(device_id);
CREATE INDEX IF NOT EXISTS idx_games_platform ON games(platform);
CREATE INDEX IF NOT EXISTS idx_games_norm_title ON games(normalized_title);
CREATE INDEX IF NOT EXISTS idx_games_device_game_id ON games(device_id, device_game_id);

CREATE VIRTUAL TABLE IF NOT EXISTS games_fts USING fts5(
    title,
    normalized_title,
    platform,
    genre,
    developer,
    publisher,
    description,
    content='games',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS games_ai AFTER INSERT ON games BEGIN
    INSERT INTO games_fts(rowid, title, normalized_title, platform, genre, developer, publisher, description)
    VALUES (new.id, new.title, new.normalized_title, new.platform, new.genre, new.developer, new.publisher, new.description);
END;

CREATE TRIGGER IF NOT EXISTS games_ad AFTER DELETE ON games BEGIN
    INSERT INTO games_fts(games_fts, rowid, title, normalized_title, platform, genre, developer, publisher, description)
    VALUES ('delete', old.id, old.title, old.normalized_title, old.platform, old.genre, old.developer, old.publisher, old.description);
END;

CREATE TRIGGER IF NOT EXISTS games_au AFTER UPDATE ON games BEGIN
    INSERT INTO games_fts(games_fts, rowid, title, normalized_title, platform, genre, developer, publisher, description)
    VALUES ('delete', old.id, old.title, old.normalized_title, old.platform, old.genre, old.developer, old.publisher, old.description);
    INSERT INTO games_fts(rowid, title, normalized_title, platform, genre, developer, publisher, description)
    VALUES (new.id, new.title, new.normalized_title, new.platform, new.genre, new.developer, new.publisher, new.description);
END;

CREATE TABLE IF NOT EXISTS installed_emulators (
    device_id TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    package_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    version_name TEXT NOT NULL DEFAULT '',
    version_code INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT 'standalone',
    supported_platforms_json TEXT NOT NULL DEFAULT '[]',
    is_custom INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(device_id, package_name)
);

CREATE TABLE IF NOT EXISTS retroarch_cores (
    device_id TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    core_name TEXT NOT NULL,
    file_name TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'config',
    supported_platforms_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY(device_id, core_name, file_name)
);

CREATE TABLE IF NOT EXISTS device_tokens (
    device_id TEXT PRIMARY KEY,
    bearer_token TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    status TEXT NOT NULL,
    snapshot_hash TEXT,
    games_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    created_at INTEGER NOT NULL
);
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _round_mb(size_bytes: int) -> float:
    return round((size_bytes / (1024.0 * 1024.0)) * 100.0) / 100.0


def _order_clause(sort_by: str, alias: str = "g") -> str:
    if sort_by == "size_desc":
        return f"{alias}.file_size_bytes DESC, LOWER({alias}.title) ASC"
    if sort_by == "size_asc":
        return f"{alias}.file_size_bytes ASC, LOWER({alias}.title) ASC"
    if sort_by == "title":
        return f"LOWER({alias}.title) ASC"
    if sort_by == "last_played":
        return f"COALESCE({alias}.last_played_timestamp, 0) DESC, LOWER({alias}.title) ASC"
    return (
        f"{alias}.has_save_data DESC, "
        f"COALESCE({alias}.last_played_timestamp, 0) DESC, "
        f"{alias}.title ASC"
    )


class HubDatabase:
    def __init__(self, db_path: str, *, journal_mode: str = "WAL") -> None:
        self.db_path = db_path
        clean_mode = (journal_mode or "WAL").strip().upper()
        self.journal_mode = (
            clean_mode if clean_mode in VALID_SQLITE_JOURNAL_MODES else "WAL"
        )
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def initialize(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA journal_mode = {self.journal_mode}")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._conn is None:
                self.initialize()
            assert self._conn is not None
            yield self._conn

    def seed_static_devices(self, devices: list[StaticDeviceConfig]) -> None:
        if not devices:
            return
        with self._connection() as conn:
            for dev in devices:
                conn.execute(
                    """
                    INSERT INTO devices (device_id, device_name, lan_mcp_url, auth_required)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(device_id) DO UPDATE SET
                        device_name = COALESCE(NULLIF(excluded.device_name, ''), devices.device_name),
                        lan_mcp_url = COALESCE(NULLIF(excluded.lan_mcp_url, ''), devices.lan_mcp_url),
                        auth_required = CASE WHEN excluded.auth_required = 1 THEN 1 ELSE devices.auth_required END
                    """,
                    (
                        dev.device_id,
                        dev.device_name or dev.device_id,
                        dev.lan_mcp_url,
                        1 if dev.bearer_token else 0,
                    ),
                )
            conn.commit()

    def ingest_snapshot(
        self,
        payload: SyncSnapshotPayload,
        *,
        direction: str = "push",
        mark_online: bool = True,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        now_ms = _now_ms()
        synced_at = payload.synced_at if payload.synced_at > 0 else now_ms

        with self._connection() as conn:
            existing = conn.execute(
                "SELECT last_snapshot_hash, games_count, played_count, total_storage_bytes FROM devices WHERE device_id = ?",
                (payload.device_id,),
            ).fetchone()

            if existing is not None and existing["last_snapshot_hash"] == payload.snapshot_hash:
                conn.execute(
                    """
                    UPDATE devices SET
                        device_name = ?,
                        app_version = ?,
                        lan_mcp_url = COALESCE(?, lan_mcp_url),
                        auth_required = ?,
                        retroarch_base_path = COALESCE(?, retroarch_base_path),
                        last_synced_at = ?,
                        last_seen_at = CASE WHEN ? = 1 THEN ? ELSE last_seen_at END,
                        is_online = CASE WHEN ? = 1 THEN 1 ELSE is_online END,
                        last_health_error = CASE WHEN ? = 1 THEN NULL ELSE last_health_error END
                    WHERE device_id = ?
                    """,
                    (
                        payload.device_name,
                        payload.app_version,
                        payload.lan_mcp_url,
                        1 if payload.auth_required else 0,
                        payload.retroarch_base_path,
                        synced_at,
                        1 if mark_online else 0,
                        now_ms,
                        1 if mark_online else 0,
                        1 if mark_online else 0,
                        payload.device_id,
                    ),
                )
                duration_ms = int((time.perf_counter() - started) * 1000)
                self._record_sync_history(
                    conn,
                    device_id=payload.device_id,
                    direction=direction,
                    status="unchanged",
                    snapshot_hash=payload.snapshot_hash,
                    games_count=int(existing["games_count"]),
                    duration_ms=duration_ms,
                    error_message=None,
                    created_at=now_ms,
                )
                conn.commit()
                return {
                    "status": "unchanged",
                    "device_id": payload.device_id,
                    "device_name": payload.device_name,
                    "snapshot_hash": payload.snapshot_hash,
                    "games_count": int(existing["games_count"]),
                    "played_count": int(existing["played_count"]),
                    "total_storage_bytes": int(existing["total_storage_bytes"]),
                    "emulators_count": len(payload.installed_emulators),
                    "cores_count": len(payload.retroarch_cores),
                    "duration_ms": duration_ms,
                }

            total_games = len(payload.games)
            played_count = sum(1 for g in payload.games if g.has_save_data)
            total_bytes = sum(max(0, int(g.file_size_bytes)) for g in payload.games)

            with conn:
                conn.execute(
                    """
                    INSERT INTO devices (
                        device_id, device_name, app_version, lan_mcp_url, auth_required,
                        retroarch_base_path, last_snapshot_hash, last_synced_at, last_seen_at,
                        is_online, last_health_error, games_count, played_count, total_storage_bytes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                    ON CONFLICT(device_id) DO UPDATE SET
                        device_name = excluded.device_name,
                        app_version = excluded.app_version,
                        lan_mcp_url = COALESCE(excluded.lan_mcp_url, devices.lan_mcp_url),
                        auth_required = excluded.auth_required,
                        retroarch_base_path = excluded.retroarch_base_path,
                        last_snapshot_hash = excluded.last_snapshot_hash,
                        last_synced_at = excluded.last_synced_at,
                        last_seen_at = CASE WHEN ? = 1 THEN ? ELSE devices.last_seen_at END,
                        is_online = CASE WHEN ? = 1 THEN 1 ELSE devices.is_online END,
                        last_health_error = CASE WHEN ? = 1 THEN NULL ELSE devices.last_health_error END,
                        games_count = excluded.games_count,
                        played_count = excluded.played_count,
                        total_storage_bytes = excluded.total_storage_bytes
                    """,
                    (
                        payload.device_id,
                        payload.device_name,
                        payload.app_version,
                        payload.lan_mcp_url,
                        1 if payload.auth_required else 0,
                        payload.retroarch_base_path,
                        payload.snapshot_hash,
                        synced_at,
                        now_ms if mark_online else None,
                        1 if mark_online else 0,
                        total_games,
                        played_count,
                        total_bytes,
                        1 if mark_online else 0,
                        now_ms,
                        1 if mark_online else 0,
                        1 if mark_online else 0,
                    ),
                )

                existing_rows = conn.execute(
                    "SELECT id, rom_path FROM games WHERE device_id = ?",
                    (payload.device_id,),
                ).fetchall()
                existing_id_by_path = {row["rom_path"]: int(row["id"]) for row in existing_rows}

                dedup_games: dict[str, Any] = {}
                for g in payload.games:
                    dedup_games[g.rom_path] = g

                removed_paths = [
                    rom_path for rom_path in existing_id_by_path if rom_path not in dedup_games
                ]
                for i in range(0, len(removed_paths), 400):
                    chunk = removed_paths[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM games WHERE device_id = ? AND rom_path IN ({placeholders})",
                        (payload.device_id, *chunk),
                    )

                for rom_path, game in dedup_games.items():
                    norm_title = (
                        game.normalized_title.strip().lower()
                        or RomFilenameNormalizer.normalize_for_matching(game.title)
                    )
                    norm_platform = normalize_platform(game.platform)
                    save_files_json = json.dumps(
                        [sf.model_dump() for sf in game.save_files], separators=(",", ":")
                    )
                    existing_hub_id = existing_id_by_path.get(rom_path)
                    if existing_hub_id is not None:
                        conn.execute(
                            """
                            UPDATE games SET
                                device_game_id = ?,
                                title = ?,
                                normalized_title = ?,
                                platform = ?,
                                file_size_bytes = ?,
                                file_modified_at = ?,
                                description = ?,
                                genre = ?,
                                release_date = ?,
                                developer = ?,
                                publisher = ?,
                                players = ?,
                                rating = ?,
                                cover_art_path = ?,
                                manual_pdf_path = ?,
                                has_save_data = ?,
                                save_files_json = ?,
                                last_played_timestamp = ?,
                                metadata_source = ?
                            WHERE id = ?
                            """,
                            (
                                game.device_game_id,
                                game.title,
                                norm_title,
                                norm_platform,
                                game.file_size_bytes,
                                game.file_modified_at,
                                game.description,
                                game.genre,
                                game.release_date,
                                game.developer,
                                game.publisher,
                                game.players,
                                game.rating,
                                game.cover_art_path,
                                game.manual_pdf_path,
                                1 if game.has_save_data else 0,
                                save_files_json,
                                game.last_played_timestamp,
                                game.metadata_source,
                                existing_hub_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO games (
                                device_id, device_game_id, title, normalized_title, platform, rom_path,
                                file_size_bytes, file_modified_at, description, genre, release_date,
                                developer, publisher, players, rating, cover_art_path, manual_pdf_path,
                                has_save_data, save_files_json, last_played_timestamp, metadata_source
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                payload.device_id,
                                game.device_game_id,
                                game.title,
                                norm_title,
                                norm_platform,
                                rom_path,
                                game.file_size_bytes,
                                game.file_modified_at,
                                game.description,
                                game.genre,
                                game.release_date,
                                game.developer,
                                game.publisher,
                                game.players,
                                game.rating,
                                game.cover_art_path,
                                game.manual_pdf_path,
                                1 if game.has_save_data else 0,
                                save_files_json,
                                game.last_played_timestamp,
                                game.metadata_source,
                            ),
                        )

                conn.execute(
                    "DELETE FROM installed_emulators WHERE device_id = ?",
                    (payload.device_id,),
                )
                for emu in payload.installed_emulators:
                    conn.execute(
                        """
                        INSERT INTO installed_emulators (
                            device_id, package_name, display_name, version_name,
                            version_code, category, supported_platforms_json, is_custom
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            payload.device_id,
                            emu.package_name,
                            emu.display_name,
                            emu.version_name,
                            emu.version_code,
                            emu.category,
                            json.dumps([normalize_platform(p) for p in emu.supported_platforms]),
                            1 if emu.is_custom else 0,
                        ),
                    )

                conn.execute(
                    "DELETE FROM retroarch_cores WHERE device_id = ?",
                    (payload.device_id,),
                )
                for core in payload.retroarch_cores:
                    conn.execute(
                        """
                        INSERT INTO retroarch_cores (
                            device_id, core_name, file_name, path, source, supported_platforms_json
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            payload.device_id,
                            core.core_name,
                            core.file_name,
                            core.path,
                            core.source,
                            json.dumps([normalize_platform(p) for p in core.supported_platforms]),
                        ),
                    )

                duration_ms = int((time.perf_counter() - started) * 1000)
                self._record_sync_history(
                    conn,
                    device_id=payload.device_id,
                    direction=direction,
                    status="updated",
                    snapshot_hash=payload.snapshot_hash,
                    games_count=total_games,
                    duration_ms=duration_ms,
                    error_message=None,
                    created_at=now_ms,
                )

            return {
                "status": "updated",
                "device_id": payload.device_id,
                "device_name": payload.device_name,
                "snapshot_hash": payload.snapshot_hash,
                "games_count": total_games,
                "played_count": played_count,
                "total_storage_bytes": total_bytes,
                "emulators_count": len(payload.installed_emulators),
                "cores_count": len(payload.retroarch_cores),
                "duration_ms": duration_ms,
            }

    def _record_sync_history(
        self,
        conn: sqlite3.Connection,
        *,
        device_id: str,
        direction: str,
        status: str,
        snapshot_hash: str | None,
        games_count: int,
        duration_ms: int,
        error_message: str | None,
        created_at: int,
    ) -> None:
        conn.execute(
            """
            INSERT INTO sync_history (
                device_id, direction, status, snapshot_hash, games_count, duration_ms, error_message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id,
                direction,
                status,
                snapshot_hash,
                games_count,
                duration_ms,
                error_message,
                created_at,
            ),
        )
        conn.execute(
            """
            DELETE FROM sync_history
            WHERE id NOT IN (SELECT id FROM sync_history ORDER BY id DESC LIMIT 100)
            """
        )

    def record_sync_error(self, device_id: str, direction: str, error_message: str) -> None:
        with self._connection() as conn:
            self._record_sync_history(
                conn,
                device_id=device_id,
                direction=direction,
                status="error",
                snapshot_hash=None,
                games_count=0,
                duration_ms=0,
                error_message=error_message[:500],
                created_at=_now_ms(),
            )
            conn.commit()

    def update_device_health(
        self,
        device_id: str,
        *,
        is_online: bool,
        error: str | None = None,
        app_version: str | None = None,
    ) -> None:
        now_ms = _now_ms()
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE devices SET
                    is_online = ?,
                    last_seen_at = CASE WHEN ? = 1 THEN ? ELSE last_seen_at END,
                    last_health_error = ?,
                    app_version = COALESCE(?, app_version)
                WHERE device_id = ?
                """,
                (
                    1 if is_online else 0,
                    1 if is_online else 0,
                    now_ms,
                    error,
                    app_version,
                    device_id,
                ),
            )
            conn.commit()

    def list_devices(self) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT d.*,
                       (SELECT COUNT(*) FROM installed_emulators e WHERE e.device_id = d.device_id AND e.category != 'launcher') AS emulators_count,
                       (SELECT COUNT(*) FROM retroarch_cores c WHERE c.device_id = d.device_id) AS cores_count
                FROM devices d
                ORDER BY d.is_online DESC, d.last_synced_at DESC, d.device_name ASC
                """
            ).fetchall()
            return [self._device_row_to_dict(row) for row in rows]

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT d.*,
                       (SELECT COUNT(*) FROM installed_emulators e WHERE e.device_id = d.device_id AND e.category != 'launcher') AS emulators_count,
                       (SELECT COUNT(*) FROM retroarch_cores c WHERE c.device_id = d.device_id) AS cores_count
                FROM devices d
                WHERE d.device_id = ?
                LIMIT 1
                """,
                (device_id,),
            ).fetchone()
            return self._device_row_to_dict(row) if row is not None else None

    def _device_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        total_bytes = int(row["total_storage_bytes"] or 0)
        games_count = int(row["games_count"] or 0)
        played_count = int(row["played_count"] or 0)
        return {
            "device_id": row["device_id"],
            "device_name": row["device_name"],
            "app_version": row["app_version"],
            "lan_mcp_url": row["lan_mcp_url"],
            "auth_required": bool(row["auth_required"]),
            "retroarch_base_path": row["retroarch_base_path"],
            "last_snapshot_hash": row["last_snapshot_hash"],
            "last_synced_at": row["last_synced_at"],
            "last_seen_at": row["last_seen_at"],
            "is_online": bool(row["is_online"]),
            "last_health_error": row["last_health_error"],
            "games_count": games_count,
            "played_count": played_count,
            "backlog_count": max(0, games_count - played_count),
            "total_storage_bytes": total_bytes,
            "total_storage_mb": _round_mb(total_bytes),
            "emulators_count": int(row["emulators_count"] or 0),
            "cores_count": int(row["cores_count"] or 0),
        }

    def search_games(
        self,
        *,
        query: str | None = None,
        platform: str | None = None,
        genre: str | None = None,
        has_save_data: bool | None = None,
        sort_by: str = "default",
        limit: int = 25,
        device_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clean_sort = sort_by if sort_by in VALID_SORT_OPTIONS else "default"
        clamped_limit = max(1, min(100, limit))
        norm_platform = normalize_platform(platform) if platform and platform.strip() else None
        raw_query = query.strip() if query and query.strip() else None
        clean_device = device_id.strip() if device_id and device_id.strip() else None
        clean_genre = genre.strip() if genre and genre.strip() else None

        with self._connection() as conn:
            order_sql = _order_clause(clean_sort, alias="g")
            filters: list[str] = []
            params: list[Any] = []
            if clean_device is not None:
                filters.append("g.device_id = ?")
                params.append(clean_device)
            if norm_platform is not None:
                filters.append("LOWER(g.platform) = LOWER(?)")
                params.append(norm_platform)
            if clean_genre is not None:
                filters.append("LOWER(COALESCE(g.genre, '')) LIKE '%' || LOWER(?) || '%'")
                params.append(clean_genre)
            if has_save_data is not None:
                filters.append("g.has_save_data = ?")
                params.append(1 if has_save_data else 0)

            fts_query = FtsQuerySanitizer.to_prefix_match_query(raw_query)
            if fts_query is not None:
                where_extra = (" AND " + " AND ".join(filters)) if filters else ""
                sql_fts = f"""
                    SELECT g.*, d.device_name, d.is_online
                    FROM games g
                    JOIN games_fts ON games_fts.rowid = g.id
                    JOIN devices d ON d.device_id = g.device_id
                    WHERE games_fts MATCH ?{where_extra}
                    ORDER BY {order_sql}
                    LIMIT ?
                """
                rows = conn.execute(sql_fts, (fts_query, *params, clamped_limit)).fetchall()
                if rows:
                    return [self._game_row_to_dict(r) for r in rows]

            like_filters = list(filters)
            like_params = list(params)
            if raw_query is not None:
                like_filters.append(
                    "(LOWER(g.title) LIKE '%' || LOWER(?) || '%' "
                    "OR LOWER(COALESCE(g.description, '')) LIKE '%' || LOWER(?) || '%' "
                    "OR LOWER(COALESCE(g.genre, '')) LIKE '%' || LOWER(?) || '%')"
                )
                like_params.extend([raw_query, raw_query, raw_query])

            where_clause = ("WHERE " + " AND ".join(like_filters)) if like_filters else ""
            sql_like = f"""
                SELECT g.*, d.device_name, d.is_online
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                {where_clause}
                ORDER BY {order_sql}
                LIMIT ?
            """
            rows = conn.execute(sql_like, (*like_params, clamped_limit)).fetchall()
            return [self._game_row_to_dict(r) for r in rows]

    def get_game_by_id(
        self, game_id: int, *, device_id: str | None = None
    ) -> dict[str, Any] | None:
        clean_device = device_id.strip() if device_id and device_id.strip() else None
        with self._connection() as conn:
            if clean_device is None:
                row = conn.execute(
                    """
                    SELECT g.*, d.device_name, d.is_online, d.last_synced_at, d.lan_mcp_url
                    FROM games g
                    JOIN devices d ON d.device_id = g.device_id
                    WHERE g.id = ?
                    LIMIT 1
                    """,
                    (game_id,),
                ).fetchone()
                return self._game_row_to_dict(row) if row is not None else None

            row = conn.execute(
                """
                SELECT g.*, d.device_name, d.is_online, d.last_synced_at, d.lan_mcp_url
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                WHERE g.device_id = ? AND g.id = ?
                LIMIT 1
                """,
                (clean_device, game_id),
            ).fetchone()
            if row is not None:
                return self._game_row_to_dict(row)

            row = conn.execute(
                """
                SELECT g.*, d.device_name, d.is_online, d.last_synced_at, d.lan_mcp_url
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                WHERE g.device_id = ? AND g.device_game_id = ?
                LIMIT 1
                """,
                (clean_device, game_id),
            ).fetchone()
            return self._game_row_to_dict(row) if row is not None else None

    def find_games_by_title(
        self, title: str, *, device_id: str | None = None
    ) -> list[dict[str, Any]]:
        clean_title = title.strip()
        if not clean_title:
            return []
        norm = RomFilenameNormalizer.normalize_for_matching(clean_title)
        clean_device = device_id.strip() if device_id and device_id.strip() else None

        with self._connection() as conn:
            dev_filter = "AND g.device_id = ?" if clean_device is not None else ""
            dev_param = (clean_device,) if clean_device is not None else ()
            rows = conn.execute(
                f"""
                SELECT g.*, d.device_name, d.is_online, d.last_synced_at, d.lan_mcp_url
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                WHERE (LOWER(g.title) = LOWER(?) OR g.normalized_title = ?)
                {dev_filter}
                ORDER BY d.is_online DESC, g.has_save_data DESC, d.device_name ASC
                """,
                (clean_title, norm, *dev_param),
            ).fetchall()
            if rows:
                return [self._game_row_to_dict(r) for r in rows]

            rows = conn.execute(
                f"""
                SELECT g.*, d.device_name, d.is_online, d.last_synced_at, d.lan_mcp_url
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                WHERE LOWER(g.title) LIKE '%' || LOWER(?) || '%'
                {dev_filter}
                ORDER BY LENGTH(g.title) ASC, d.is_online DESC
                LIMIT 10
                """,
                (clean_title, *dev_param),
            ).fetchall()
            return [self._game_row_to_dict(r) for r in rows]

    def find_other_device_copies(
        self, *, normalized_title: str, platform: str, exclude_device_id: str
    ) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT g.id, g.device_id, g.device_game_id, g.title, g.platform,
                       g.has_save_data, g.last_played_timestamp,
                       d.device_name, d.is_online
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                WHERE g.normalized_title = ?
                  AND LOWER(g.platform) = LOWER(?)
                  AND g.device_id != ?
                ORDER BY d.is_online DESC, d.device_name ASC
                """,
                (normalized_title, platform, exclude_device_id),
            ).fetchall()
            return [
                {
                    "game_id": int(r["id"]),
                    "device_game_id": int(r["device_game_id"]),
                    "device_id": r["device_id"],
                    "device_name": r["device_name"],
                    "device_online": bool(r["is_online"]),
                    "title": r["title"],
                    "platform": r["platform"],
                    "has_save_data": bool(r["has_save_data"]),
                    "last_played_timestamp": r["last_played_timestamp"],
                }
                for r in rows
            ]

    def get_compatible_emulators_for_device(
        self, *, device_id: str, platform: str
    ) -> list[dict[str, Any]]:
        snapshot = self.get_emulators_snapshot(platform=platform, device_id=device_id)
        return snapshot["installed_emulators"]

    def get_emulators_snapshot(
        self, *, platform: str | None = None, device_id: str | None = None
    ) -> dict[str, Any]:
        norm_platform = normalize_platform(platform) if platform and platform.strip() else None
        clean_device = device_id.strip() if device_id and device_id.strip() else None

        with self._connection() as conn:
            dev_where = "WHERE device_id = ?" if clean_device is not None else ""
            dev_params = (clean_device,) if clean_device is not None else ()
            device_rows = conn.execute(
                f"SELECT * FROM devices {dev_where} ORDER BY is_online DESC, device_name ASC",
                dev_params,
            ).fetchall()

            dev_map = {r["device_id"]: r for r in device_rows}

            emu_sql = (
                "SELECT * FROM installed_emulators"
                + (" WHERE device_id = ?" if clean_device is not None else "")
                + " ORDER BY device_id ASC, display_name ASC"
            )
            emu_rows = conn.execute(emu_sql, dev_params).fetchall()

            core_sql = (
                "SELECT * FROM retroarch_cores"
                + (" WHERE device_id = ?" if clean_device is not None else "")
                + " ORDER BY device_id ASC, core_name ASC"
            )
            core_rows = conn.execute(core_sql, dev_params).fetchall()

        filtered_cores: list[dict[str, Any]] = []
        core_platforms_by_device: dict[str, set[str]] = {}
        for row in core_rows:
            supported = json.loads(row["supported_platforms_json"] or "[]")
            dev_id = row["device_id"]
            if norm_platform is None or norm_platform in supported:
                dev = dev_map.get(dev_id)
                filtered_cores.append(
                    {
                        "device_id": dev_id,
                        "device_name": dev["device_name"] if dev else dev_id,
                        "core_name": row["core_name"],
                        "file_name": row["file_name"],
                        "path": row["path"],
                        "source": row["source"],
                        "supported_platforms": supported,
                    }
                )
            core_platforms_by_device.setdefault(dev_id, set()).update(supported)

        filtered_emulators: list[dict[str, Any]] = []
        for row in emu_rows:
            category = row["category"]
            supported = json.loads(row["supported_platforms_json"] or "[]")
            dev_id = row["device_id"]
            if norm_platform is not None:
                if category == "launcher":
                    continue
                matches_static = norm_platform in supported
                matches_core = (
                    category == "retroarch"
                    and norm_platform in core_platforms_by_device.get(dev_id, set())
                )
                if not (matches_static or matches_core or row["is_custom"]):
                    continue
            dev = dev_map.get(dev_id)
            filtered_emulators.append(
                {
                    "device_id": dev_id,
                    "device_name": dev["device_name"] if dev else dev_id,
                    "device_online": bool(dev["is_online"]) if dev else False,
                    "package_name": row["package_name"],
                    "display_name": row["display_name"],
                    "version_name": row["version_name"],
                    "version_code": int(row["version_code"] or 0),
                    "category": category,
                    "is_custom": bool(row["is_custom"]),
                    "supported_platforms": supported,
                }
            )

        retroarch_base_path = None
        if clean_device and clean_device in dev_map:
            retroarch_base_path = dev_map[clean_device]["retroarch_base_path"]
        elif len(device_rows) == 1:
            retroarch_base_path = device_rows[0]["retroarch_base_path"]

        return {
            "platform_filter": norm_platform,
            "device_id": clean_device,
            "retroarch_base_path": retroarch_base_path,
            "installed_count": len(filtered_emulators),
            "installed_emulators": filtered_emulators,
            "retroarch_cores_count": len(filtered_cores),
            "retroarch_cores": filtered_cores,
        }

    def get_library_stats(self, *, device_id: str | None = None) -> dict[str, Any]:
        clean_device = device_id.strip() if device_id and device_id.strip() else None
        with self._connection() as conn:
            where = "WHERE device_id = ?" if clean_device is not None else ""
            params = (clean_device,) if clean_device is not None else ()

            totals = conn.execute(
                f"""
                SELECT COUNT(*) AS total_games,
                       COALESCE(SUM(CASE WHEN has_save_data = 1 THEN 1 ELSE 0 END), 0) AS played_count,
                       COALESCE(SUM(file_size_bytes), 0) AS total_bytes
                FROM games {where}
                """,
                params,
            ).fetchone()

            platform_rows = conn.execute(
                f"""
                SELECT platform,
                       COUNT(*) AS game_count,
                       COALESCE(SUM(CASE WHEN has_save_data = 1 THEN 1 ELSE 0 END), 0) AS played_count,
                       COALESCE(SUM(file_size_bytes), 0) AS total_bytes
                FROM games {where}
                GROUP BY platform
                ORDER BY game_count DESC, platform ASC
                """,
                params,
            ).fetchall()

            dev_where = "WHERE d.device_id = ?" if clean_device is not None else ""
            device_rows = conn.execute(
                f"SELECT * FROM devices d {dev_where} ORDER BY d.is_online DESC, d.device_name ASC",
                params,
            ).fetchall()

            per_device_platforms = conn.execute(
                f"""
                SELECT device_id, platform,
                       COUNT(*) AS game_count,
                       COALESCE(SUM(CASE WHEN has_save_data = 1 THEN 1 ELSE 0 END), 0) AS played_count,
                       COALESCE(SUM(file_size_bytes), 0) AS total_bytes
                FROM games {where}
                GROUP BY device_id, platform
                ORDER BY game_count DESC, platform ASC
                """,
                params,
            ).fetchall()

        total_games = int(totals["total_games"] or 0)
        played_count = int(totals["played_count"] or 0)
        total_bytes = int(totals["total_bytes"] or 0)

        platforms_by_dev: dict[str, list[dict[str, Any]]] = {}
        for row in per_device_platforms:
            gc = int(row["game_count"] or 0)
            pc = int(row["played_count"] or 0)
            sb = int(row["total_bytes"] or 0)
            platforms_by_dev.setdefault(row["device_id"], []).append(
                {
                    "platform": row["platform"],
                    "game_count": gc,
                    "played_count": pc,
                    "backlog_count": max(0, gc - pc),
                    "storage_bytes": sb,
                    "storage_mb": _round_mb(sb),
                }
            )

        devices_list = []
        last_synced_at = None
        for d in device_rows:
            d_synced = d["last_synced_at"]
            if d_synced is not None and (last_synced_at is None or d_synced > last_synced_at):
                last_synced_at = d_synced
            gc = int(d["games_count"] or 0)
            pc = int(d["played_count"] or 0)
            sb = int(d["total_storage_bytes"] or 0)
            devices_list.append(
                {
                    "device_id": d["device_id"],
                    "device_name": d["device_name"],
                    "is_online": bool(d["is_online"]),
                    "last_synced_at": d_synced,
                    "last_seen_at": d["last_seen_at"],
                    "game_count": gc,
                    "played_count": pc,
                    "backlog_count": max(0, gc - pc),
                    "storage_bytes": sb,
                    "storage_mb": _round_mb(sb),
                    "platforms": platforms_by_dev.get(d["device_id"], []),
                }
            )

        return {
            "device_id": clean_device,
            "devices_count": len(devices_list),
            "online_devices_count": sum(1 for d in devices_list if d["is_online"]),
            "total_games": total_games,
            "played_count": played_count,
            "backlog_count": max(0, total_games - played_count),
            "platforms_count": len(platform_rows),
            "total_storage_bytes": total_bytes,
            "total_storage_mb": _round_mb(total_bytes),
            "last_synced_at": last_synced_at,
            "platforms": [
                {
                    "platform": r["platform"],
                    "game_count": int(r["game_count"] or 0),
                    "played_count": int(r["played_count"] or 0),
                    "backlog_count": max(
                        0, int(r["game_count"] or 0) - int(r["played_count"] or 0)
                    ),
                    "storage_bytes": int(r["total_bytes"] or 0),
                    "storage_mb": _round_mb(int(r["total_bytes"] or 0)),
                }
                for r in platform_rows
            ],
            "devices": devices_list,
        }

    def get_all_owned_entries(self, *, device_id: str | None = None) -> list[OwnedEntry]:
        clean_device = device_id.strip() if device_id and device_id.strip() else None
        with self._connection() as conn:
            where = "WHERE g.device_id = ?" if clean_device is not None else ""
            params = (clean_device,) if clean_device is not None else ()
            rows = conn.execute(
                f"""
                SELECT g.device_id, d.device_name, g.normalized_title, g.platform
                FROM games g
                JOIN devices d ON d.device_id = g.device_id
                {where}
                """,
                params,
            ).fetchall()
            return [
                OwnedEntry(
                    device_id=r["device_id"],
                    device_name=r["device_name"],
                    normalized_title=r["normalized_title"],
                    platform=r["platform"],
                )
                for r in rows
            ]

    def get_recent_sync_history(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_history ORDER BY id DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def _game_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "id": int(row["id"]),
            "device_id": row["device_id"],
            "device_name": row["device_name"] if "device_name" in keys else row["device_id"],
            "device_online": bool(row["is_online"]) if "is_online" in keys else False,
            "last_synced_at": row["last_synced_at"] if "last_synced_at" in keys else None,
            "lan_mcp_url": row["lan_mcp_url"] if "lan_mcp_url" in keys else None,
            "device_game_id": int(row["device_game_id"]),
            "title": row["title"],
            "normalized_title": row["normalized_title"],
            "platform": row["platform"],
            "rom_path": row["rom_path"],
            "file_size_bytes": int(row["file_size_bytes"] or 0),
            "file_modified_at": int(row["file_modified_at"] or 0),
            "description": row["description"],
            "genre": row["genre"],
            "release_date": row["release_date"],
            "developer": row["developer"],
            "publisher": row["publisher"],
            "players": row["players"],
            "rating": row["rating"],
            "cover_art_path": row["cover_art_path"],
            "manual_pdf_path": row["manual_pdf_path"],
            "has_save_data": bool(row["has_save_data"]),
            "save_files": json.loads(row["save_files_json"] or "[]"),
            "last_played_timestamp": row["last_played_timestamp"],
            "metadata_source": row["metadata_source"],
        }

    # Async wrappers so FastAPI/Starlette/MCP tools never block the event loop.
    async def a_ingest_snapshot(
        self, payload: SyncSnapshotPayload, *, direction: str = "push", mark_online: bool = True
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.ingest_snapshot, payload, direction=direction, mark_online=mark_online
        )

    async def a_search_games(self, **kwargs: Any) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.search_games, **kwargs)

    async def a_get_game_by_id(
        self, game_id: int, *, device_id: str | None = None
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.get_game_by_id, game_id, device_id=device_id)

    async def a_find_games_by_title(
        self, title: str, *, device_id: str | None = None
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.find_games_by_title, title, device_id=device_id)

    async def a_find_other_device_copies(self, **kwargs: Any) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.find_other_device_copies, **kwargs)

    async def a_get_compatible_emulators_for_device(
        self, *, device_id: str, platform: str
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self.get_compatible_emulators_for_device, device_id=device_id, platform=platform
        )

    async def a_get_emulators_snapshot(
        self, *, platform: str | None = None, device_id: str | None = None
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.get_emulators_snapshot, platform=platform, device_id=device_id
        )

    async def a_get_library_stats(self, *, device_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_library_stats, device_id=device_id)

    async def a_list_devices(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.list_devices)

    async def a_get_device(self, device_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.get_device, device_id)

    async def a_update_device_health(self, device_id: str, **kwargs: Any) -> None:
        await asyncio.to_thread(self.update_device_health, device_id, **kwargs)

    async def a_record_sync_error(
        self, device_id: str, direction: str, error_message: str
    ) -> None:
        await asyncio.to_thread(self.record_sync_error, device_id, direction, error_message)

    async def a_get_all_owned_entries(
        self, *, device_id: str | None = None
    ) -> list[OwnedEntry]:
        return await asyncio.to_thread(self.get_all_owned_entries, device_id=device_id)

    def set_device_token(self, device_id: str, bearer_token: str) -> None:
        now_ms = _now_ms()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO device_tokens (device_id, bearer_token, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    bearer_token = excluded.bearer_token,
                    updated_at = excluded.updated_at
                """,
                (device_id.strip(), bearer_token.strip(), now_ms),
            )
            conn.commit()

    def delete_device_token(self, device_id: str) -> bool:
        with self._connection() as conn:
            cur = conn.execute(
                "DELETE FROM device_tokens WHERE device_id = ?",
                (device_id.strip(),),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_device_token(self, device_id: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT bearer_token FROM device_tokens WHERE device_id = ? LIMIT 1",
                (device_id.strip(),),
            ).fetchone()
            if row is None:
                return None
            val = str(row["bearer_token"] or "").strip()
            return val or None

    async def a_get_recent_sync_history(self, limit: int = 20) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.get_recent_sync_history, limit)

    async def a_set_device_token(self, device_id: str, bearer_token: str) -> None:
        await asyncio.to_thread(self.set_device_token, device_id, bearer_token)

    async def a_delete_device_token(self, device_id: str) -> bool:
        return await asyncio.to_thread(self.delete_device_token, device_id)

    async def a_get_device_token(self, device_id: str) -> str | None:
        return await asyncio.to_thread(self.get_device_token, device_id)
