from __future__ import annotations

from dataclasses import dataclass, field
import json
import os


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int, minimum: int = 0) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


VALID_SQLITE_JOURNAL_MODES = frozenset({"WAL", "DELETE", "TRUNCATE", "PERSIST", "MEMORY", "OFF"})
VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})


def _parse_journal_mode(raw: str | None, default: str = "WAL") -> str:
    candidate = (raw or "").strip().upper()
    return candidate if candidate in VALID_SQLITE_JOURNAL_MODES else default


def _parse_log_level(raw: str | None, default: str = "INFO") -> str:
    candidate = (raw or "").strip().upper()
    return candidate if candidate in VALID_LOG_LEVELS else default


@dataclass(slots=True)
class StaticDeviceConfig:
    device_id: str
    device_name: str
    lan_mcp_url: str
    bearer_token: str = ""


@dataclass(slots=True)
class HubConfig:
    host: str = "0.0.0.0"
    port: int = 8765
    db_path: str = "/data/thormcp-hub.db"
    bearer_token: str = ""
    sync_token: str = ""
    allowed_hosts: list[str] = field(default_factory=lambda: ["*"])
    health_poll_interval_seconds: int = 60
    pull_sync_interval_seconds: int = 0
    default_device_bearer_token: str = ""
    device_tokens: dict[str, str] = field(default_factory=dict)
    static_devices: list[StaticDeviceConfig] = field(default_factory=list)
    igdb_client_id: str = ""
    igdb_client_secret: str = ""
    romm_base_url: str = ""
    romm_username: str = ""
    romm_password: str = ""
    romm_api_token: str = ""
    allow_launch_proxy: bool = True
    log_level: str = "INFO"
    sqlite_journal_mode: str = "WAL"

    @property
    def effective_sync_token(self) -> str:
        return self.sync_token.strip() or self.bearer_token.strip()

    @property
    def is_igdb_configured(self) -> bool:
        return bool(self.igdb_client_id.strip() and self.igdb_client_secret.strip())

    @property
    def is_romm_configured(self) -> bool:
        has_creds = bool(
            self.romm_api_token.strip()
            or (self.romm_username.strip() and self.romm_password)
        )
        return bool(self.romm_base_url.strip() and has_creds)

    @property
    def dns_rebinding_enabled(self) -> bool:
        return bool(self.allowed_hosts) and "*" not in self.allowed_hosts

    def token_for_device(self, device_id: str) -> str:
        if device_id in self.device_tokens and self.device_tokens[device_id].strip():
            return self.device_tokens[device_id].strip()
        for static_dev in self.static_devices:
            if static_dev.device_id == device_id and static_dev.bearer_token.strip():
                return static_dev.bearer_token.strip()
        return self.default_device_bearer_token.strip()

    def config_warnings(self) -> list[str]:
        warnings: list[str] = []
        if self.romm_base_url.strip() and not self.is_romm_configured:
            warnings.append(
                "ROMM_BASE_URL is set without ROMM_API_TOKEN or ROMM_USERNAME+ROMM_PASSWORD; "
                "check_romm_server is disabled."
            )
        has_igdb_id = bool(self.igdb_client_id.strip())
        has_igdb_secret = bool(self.igdb_client_secret.strip())
        if has_igdb_id != has_igdb_secret:
            warnings.append(
                "Partial IGDB config: set both IGDB_CLIENT_ID and IGDB_CLIENT_SECRET "
                "to enable search_external_gamedb."
            )
        if self.host.strip() == "0.0.0.0" and not self.bearer_token.strip():
            warnings.append(
                "HUB_BEARER_TOKEN is empty while listening on 0.0.0.0; "
                "set a Bearer token before exposing /mcp beyond trusted localhost."
            )
        return warnings

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> HubConfig:
        source = env if env is not None else os.environ

        device_tokens: dict[str, str] = {}
        raw_tokens = (source.get("DEVICE_TOKENS_JSON") or "").strip()
        if raw_tokens:
            parsed = json.loads(raw_tokens)
            if isinstance(parsed, dict):
                device_tokens = {
                    str(k).strip(): str(v).strip()
                    for k, v in parsed.items()
                    if str(k).strip()
                }

        static_devices: list[StaticDeviceConfig] = []
        raw_static = (source.get("STATIC_DEVICES_JSON") or "").strip()
        if raw_static:
            parsed_list = json.loads(raw_static)
            if isinstance(parsed_list, list):
                for item in parsed_list:
                    if not isinstance(item, dict):
                        continue
                    dev_id = str(item.get("device_id") or "").strip()
                    url = str(item.get("lan_mcp_url") or "").strip()
                    if not dev_id or not url:
                        continue
                    name = str(item.get("device_name") or dev_id).strip()
                    token = str(item.get("bearer_token") or "").strip()
                    static_devices.append(
                        StaticDeviceConfig(
                            device_id=dev_id,
                            device_name=name,
                            lan_mcp_url=url,
                            bearer_token=token,
                        )
                    )
                    if token and dev_id not in device_tokens:
                        device_tokens[dev_id] = token

        raw_hosts = source.get("ALLOWED_HOSTS")
        allowed_hosts = _parse_csv(raw_hosts) if raw_hosts is not None else ["*"]

        return cls(
            host=(source.get("HUB_HOST") or "0.0.0.0").strip(),
            port=_parse_int(source.get("HUB_PORT"), 8765, minimum=1),
            db_path=(source.get("HUB_DB_PATH") or "/data/thormcp-hub.db").strip(),
            bearer_token=(source.get("HUB_BEARER_TOKEN") or "").strip(),
            sync_token=(source.get("HUB_SYNC_TOKEN") or "").strip(),
            allowed_hosts=allowed_hosts,
            health_poll_interval_seconds=_parse_int(
                source.get("HEALTH_POLL_INTERVAL_SECONDS"), 60, minimum=0
            ),
            pull_sync_interval_seconds=_parse_int(
                source.get("PULL_SYNC_INTERVAL_SECONDS"), 0, minimum=0
            ),
            default_device_bearer_token=(
                source.get("DEFAULT_DEVICE_BEARER_TOKEN") or ""
            ).strip(),
            device_tokens=device_tokens,
            static_devices=static_devices,
            igdb_client_id=(source.get("IGDB_CLIENT_ID") or "").strip(),
            igdb_client_secret=(source.get("IGDB_CLIENT_SECRET") or "").strip(),
            romm_base_url=(source.get("ROMM_BASE_URL") or "").strip().rstrip("/"),
            romm_username=(source.get("ROMM_USERNAME") or "").strip(),
            romm_password=source.get("ROMM_PASSWORD") or "",
            romm_api_token=(source.get("ROMM_API_TOKEN") or "").strip(),
            allow_launch_proxy=_parse_bool(source.get("ALLOW_LAUNCH_PROXY"), True),
            log_level=_parse_log_level(source.get("LOG_LEVEL"), "INFO"),
            sqlite_journal_mode=_parse_journal_mode(
                source.get("HUB_SQLITE_JOURNAL_MODE"), "WAL"
            ),
        )
