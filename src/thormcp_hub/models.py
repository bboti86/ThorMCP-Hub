from __future__ import annotations

from pydantic import BaseModel, Field


class SyncSaveFile(BaseModel):
    path: str
    type: str = "save"
    modified_at: int = 0
    size_bytes: int = 0


class SyncGame(BaseModel):
    device_game_id: int
    title: str
    normalized_title: str = ""
    platform: str = "unknown"
    rom_path: str
    file_size_bytes: int = 0
    file_modified_at: int = 0
    description: str | None = None
    genre: str | None = None
    release_date: str | None = None
    developer: str | None = None
    publisher: str | None = None
    players: str | None = None
    rating: float | None = None
    cover_art_path: str | None = None
    manual_pdf_path: str | None = None
    has_save_data: bool = False
    save_files: list[SyncSaveFile] = Field(default_factory=list)
    last_played_timestamp: int | None = None
    metadata_source: str = "filename"


class SyncEmulator(BaseModel):
    package_name: str
    display_name: str
    version_name: str = ""
    version_code: int = 0
    category: str = "standalone"
    supported_platforms: list[str] = Field(default_factory=list)
    is_custom: bool = False


class SyncRetroArchCore(BaseModel):
    core_name: str
    file_name: str
    path: str = ""
    source: str = "config"
    supported_platforms: list[str] = Field(default_factory=list)


class SyncSnapshotPayload(BaseModel):
    schema_version: int = 1
    device_id: str = Field(min_length=1)
    device_name: str = Field(min_length=1)
    app_version: str = "0.2.0"
    lan_mcp_url: str | None = None
    auth_required: bool = False
    snapshot_hash: str = Field(min_length=1)
    synced_at: int = 0
    retroarch_base_path: str | None = None
    games: list[SyncGame] = Field(default_factory=list)
    installed_emulators: list[SyncEmulator] = Field(default_factory=list)
    retroarch_cores: list[SyncRetroArchCore] = Field(default_factory=list)
