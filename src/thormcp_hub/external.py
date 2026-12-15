from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import time
from typing import Any

import httpx

from thormcp_hub.catalog import igdb_platform_ids_for, normalize_platform
from thormcp_hub.config import HubConfig


def _escape_apicalypse(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _format_unix_date(ts_seconds: int | None) -> str | None:
    if not ts_seconds:
        return None
    try:
        return datetime.fromtimestamp(ts_seconds, tz=timezone.utc).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return None


def _normalize_cover_url(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    url = raw.strip()
    if url.startswith("//"):
        url = f"https:{url}"
    return url.replace("/t_thumb/", "/t_cover_big/")


class IgdbClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        clock_ms: Any = None,
    ) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=12.0)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._token_lock = asyncio.Lock()
        self._cached_client_id: str | None = None
        self._cached_client_secret: str | None = None
        self._cached_token: str | None = None
        self._token_expires_at_ms: int = 0

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _invalidate_token(self) -> None:
        async with self._token_lock:
            self._cached_token = None
            self._token_expires_at_ms = 0

    async def _get_access_token(self, client_id: str, client_secret: str) -> str:
        async with self._token_lock:
            now_ms = int(self._clock_ms())
            if (
                self._cached_token is not None
                and self._cached_client_id == client_id
                and self._cached_client_secret == client_secret
                and now_ms < self._token_expires_at_ms - 60_000
            ):
                return self._cached_token

            resp = await self._client.post(
                "https://id.twitch.tv/oauth2/token",
                params={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
            )
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Twitch OAuth failed ({resp.status_code}): {resp.text[:200]}"
                )
            data = resp.json()
            token = str(data.get("access_token") or "")
            if not token:
                raise RuntimeError("Twitch OAuth response missing access_token")
            expires_in = int(data.get("expires_in") or 3600)
            self._cached_client_id = client_id
            self._cached_client_secret = client_secret
            self._cached_token = token
            self._token_expires_at_ms = now_ms + expires_in * 1000
            return token

    async def _execute_games_query(
        self, client_id: str, client_secret: str, apicalypse_body: str
    ) -> list[dict[str, Any]]:
        token = await self._get_access_token(client_id, client_secret)
        headers = {
            "Client-ID": client_id,
            "Authorization": f"Bearer {token}",
            "Content-Type": "text/plain",
        }
        resp = await self._client.post(
            "https://api.igdb.com/v4/games",
            headers=headers,
            content=apicalypse_body,
        )
        if resp.status_code == 401:
            await self._invalidate_token()
            token = await self._get_access_token(client_id, client_secret)
            headers["Authorization"] = f"Bearer {token}"
            resp = await self._client.post(
                "https://api.igdb.com/v4/games",
                headers=headers,
                content=apicalypse_body,
            )
        if resp.status_code != 200:
            raise RuntimeError(f"IGDB request failed ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        return data if isinstance(data, list) else []

    def build_games_query(
        self,
        *,
        query: str,
        platform: str | None,
        genre: str | None,
        similar_ids: list[int],
        limit: int,
    ) -> str:
        parts = [
            "fields id,name,summary,first_release_date,total_rating,genres.name,"
            "platforms.id,platforms.name,platforms.abbreviation,"
            "involved_companies.company.name,involved_companies.developer,"
            "involved_companies.publisher,cover.url,url;"
        ]
        trimmed_query = query.strip()
        if trimmed_query and not similar_ids:
            parts.append(f'search "{_escape_apicalypse(trimmed_query)}";')

        where_clauses: list[str] = []
        if similar_ids:
            ids_str = ",".join(str(x) for x in similar_ids)
            where_clauses.append(f"id = ({ids_str})")
            if trimmed_query:
                where_clauses.append(f'name ~ *"{_escape_apicalypse(trimmed_query)}"*')
        else:
            where_clauses.append("version_parent = null")

        platform_ids = igdb_platform_ids_for(platform)
        if platform_ids:
            where_clauses.append(
                f"platforms = ({','.join(str(x) for x in platform_ids)})"
            )
        if genre and genre.strip():
            where_clauses.append(f'genres.name ~ *"{_escape_apicalypse(genre.strip())}"*')

        if where_clauses:
            parts.append(f"where {' & '.join(where_clauses)};")
        parts.append(f"limit {limit};")
        return " ".join(parts)

    async def search_games(
        self,
        *,
        client_id: str,
        client_secret: str,
        query: str,
        platform: str | None = None,
        genre: str | None = None,
        similar_to: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        if not client_id.strip() or not client_secret.strip():
            raise RuntimeError("IGDB_CLIENT_ID and IGDB_CLIENT_SECRET are not configured.")
        clean_id = client_id.strip()
        clean_secret = client_secret.strip()
        clamped_limit = max(1, min(50, limit))

        similar_ids: list[int] = []
        if similar_to and similar_to.strip():
            escaped = _escape_apicalypse(similar_to.strip())
            sim_body = (
                f'fields name,similar_games; search "{escaped}"; '
                "where similar_games != null; limit 3;"
            )
            matches = await self._execute_games_query(clean_id, clean_secret, sim_body)
            seen_ids: set[int] = set()
            for item in matches:
                for sid in item.get("similar_games") or []:
                    if isinstance(sid, int) and sid not in seen_ids:
                        seen_ids.add(sid)
                        similar_ids.append(sid)
                        if len(similar_ids) >= 25:
                            break
                if len(similar_ids) >= 25:
                    break
            if not similar_ids:
                return []

        apicalypse = self.build_games_query(
            query=query,
            platform=platform,
            genre=genre,
            similar_ids=similar_ids,
            limit=clamped_limit,
        )
        dtos = await self._execute_games_query(clean_id, clean_secret, apicalypse)
        return [self._dto_to_result(dto) for dto in dtos]

    @staticmethod
    def _dto_to_result(dto: dict[str, Any]) -> dict[str, Any]:
        platforms = dto.get("platforms") or []
        involved = dto.get("involved_companies") or []
        developers = [
            ic["company"]["name"]
            for ic in involved
            if ic.get("developer") and ic.get("company") and ic["company"].get("name")
        ]
        publishers = [
            ic["company"]["name"]
            for ic in involved
            if ic.get("publisher") and ic.get("company") and ic["company"].get("name")
        ]
        cover = dto.get("cover") or {}
        return {
            "igdb_id": int(dto.get("id") or 0),
            "title": str(dto.get("name") or ""),
            "summary": dto.get("summary"),
            "release_date": _format_unix_date(dto.get("first_release_date")),
            "rating": dto.get("total_rating"),
            "genres": [g["name"] for g in (dto.get("genres") or []) if g.get("name")],
            "platforms": [
                p.get("abbreviation") or p.get("name")
                for p in platforms
                if p.get("abbreviation") or p.get("name")
            ],
            "platform_ids": [int(p["id"]) for p in platforms if p.get("id")],
            "developers": developers,
            "publishers": publishers,
            "cover_url": _normalize_cover_url(cover.get("url")),
            "igdb_url": dto.get("url"),
        }


class RommClient:
    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=12.0)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _auth_headers(config: HubConfig) -> dict[str, str]:
        if config.romm_api_token.strip():
            return {"Authorization": f"Bearer {config.romm_api_token.strip()}"}
        if config.romm_username.strip() or config.romm_password:
            raw = f"{config.romm_username.strip()}:{config.romm_password}".encode("utf-8")
            return {"Authorization": f"Basic {base64.b64encode(raw).decode('ascii')}"}
        return {}

    async def _fetch_platforms(
        self, base_url: str, headers: dict[str, str]
    ) -> list[dict[str, Any]]:
        resp = await self._client.get(f"{base_url}/api/platforms", headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(
                f"RomM /api/platforms returned {resp.status_code}: {resp.text[:200]}"
            )
        data = resp.json()
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            items = data.get("items") or []
            return items if isinstance(items, list) else []
        return []

    async def search_roms(
        self,
        *,
        config: HubConfig,
        query: str,
        platform: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if not config.is_romm_configured:
            raise RuntimeError("RomM integration is not configured on ThorMCP-Hub.")
        base_url = config.romm_base_url.rstrip("/")
        headers = self._auth_headers(config)
        try:
            platforms = await self._fetch_platforms(base_url, headers)
        except Exception:
            platforms = []

        platform_id = None
        if platform and platform.strip():
            target = normalize_platform(platform)
            raw_lower = platform.strip().lower()
            for p in platforms:
                slug = p.get("slug")
                fs_slug = p.get("fs_slug")
                name = p.get("name")
                if (
                    (slug and normalize_platform(slug) == target)
                    or (fs_slug and normalize_platform(fs_slug) == target)
                    or (name and normalize_platform(name) == target)
                    or (slug and slug.lower() == raw_lower)
                    or (fs_slug and fs_slug.lower() == raw_lower)
                ):
                    platform_id = p.get("id")
                    break

        params: dict[str, Any] = {
            "limit": max(1, min(100, limit)),
            "offset": 0,
        }
        if query.strip():
            params["search_term"] = query.strip()
        if platform_id is not None:
            params["platform_ids"] = platform_id

        resp = await self._client.get(
            f"{base_url}/api/roms", headers=headers, params=params
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"RomM /api/roms returned {resp.status_code}: {resp.text[:200]}"
            )
        body = resp.json()
        dtos = (
            body
            if isinstance(body, list)
            else (body.get("items") or body.get("results") or [])
            if isinstance(body, dict)
            else []
        )

        platform_lookup = {p.get("id"): p for p in platforms if p.get("id") is not None}
        results: list[dict[str, Any]] = []
        for dto in dtos:
            pid = dto.get("platform_id")
            resolved = platform_lookup.get(pid) if pid is not None else None
            rom_id = int(dto.get("id") or 0)
            results.append(
                {
                    "romm_id": rom_id,
                    "title": dto.get("name") or dto.get("fs_name") or f"ROM #{rom_id}",
                    "file_name": dto.get("fs_name"),
                    "platform_slug": dto.get("platform_slug")
                    or (resolved.get("slug") if resolved else None)
                    or (resolved.get("fs_slug") if resolved else None),
                    "platform_name": dto.get("platform_display_name")
                    or (resolved.get("name") if resolved else None),
                    "summary": dto.get("summary"),
                    "size_bytes": dto.get("fs_size_bytes"),
                    "regions": dto.get("regions") or [],
                }
            )
        return results
