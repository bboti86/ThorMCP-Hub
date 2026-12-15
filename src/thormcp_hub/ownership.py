from __future__ import annotations

from dataclasses import dataclass

from thormcp_hub.catalog import (
    RomFilenameNormalizer,
    find_platform,
    normalize_igdb_platforms,
    normalize_platform,
)

_ARTICLES = frozenset({"the", "a", "an"})


@dataclass(frozen=True, slots=True)
class OwnedEntry:
    device_id: str
    device_name: str
    normalized_title: str
    platform: str


def canonical_token_set(title: str) -> frozenset[str]:
    norm = RomFilenameNormalizer.normalize_for_matching(title)
    tokens = [tok for tok in norm.split(" ") if tok]
    if not tokens:
        return frozenset()
    without_articles = frozenset(tok for tok in tokens if tok not in _ARTICLES)
    return without_articles if without_articles else frozenset(tokens)


def normalize_external_platform(raw: str | None) -> str | None:
    trimmed = (raw or "").strip()
    if not trimmed:
        return None
    found = find_platform(trimmed)
    return found.slug if found is not None else trimmed.lower()


class OwnedLibraryIndex:
    def __init__(self, entries: list[OwnedEntry]) -> None:
        self._by_exact_norm: dict[str, list[OwnedEntry]] = {}
        self._by_token_set: dict[frozenset[str], list[OwnedEntry]] = {}
        for entry in entries:
            norm = entry.normalized_title.strip().lower()
            if not norm:
                continue
            self._by_exact_norm.setdefault(norm, []).append(entry)
            tokens = canonical_token_set(norm)
            if len(tokens) >= 2:
                self._by_token_set.setdefault(tokens, []).append(entry)

    def find_title_matches(self, title: str) -> list[OwnedEntry]:
        norm = RomFilenameNormalizer.normalize_for_matching(title)
        if not norm:
            return []
        matches: list[OwnedEntry] = []
        seen: set[OwnedEntry] = set()
        for entry in self._by_exact_norm.get(norm, ()):
            if entry not in seen:
                seen.add(entry)
                matches.append(entry)
        tokens = canonical_token_set(title)
        if len(tokens) >= 2:
            for entry in self._by_token_set.get(tokens, ()):
                if entry not in seen:
                    seen.add(entry)
                    matches.append(entry)
        return matches


def match_local_for_igdb(
    title: str,
    platform_ids: list[int],
    platform_names: list[str],
    owned_index: OwnedLibraryIndex,
) -> list[OwnedEntry]:
    title_matches = owned_index.find_title_matches(title)
    if not title_matches:
        return []
    external_platforms = normalize_igdb_platforms(platform_ids, platform_names)
    if not external_platforms:
        return title_matches
    return [
        entry
        for entry in title_matches
        if normalize_platform(entry.platform) in external_platforms
    ]


def match_romm_for_igdb(
    igdb_title: str,
    igdb_platform_ids: list[int],
    igdb_platform_names: list[str],
    romm_results: list[dict],
) -> list[dict]:
    if not romm_results:
        return []
    target_norm = RomFilenameNormalizer.normalize_for_matching(igdb_title)
    if not target_norm:
        return []
    target_tokens = canonical_token_set(igdb_title)
    external_platforms = normalize_igdb_platforms(igdb_platform_ids, igdb_platform_names)

    matched: list[dict] = []
    for rom in romm_results:
        rom_title = str(rom.get("title") or "")
        rom_norm = RomFilenameNormalizer.normalize_for_matching(rom_title)
        title_ok = rom_norm == target_norm or (
            len(target_tokens) >= 2 and canonical_token_set(rom_title) == target_tokens
        )
        if not title_ok:
            continue
        if not external_platforms:
            matched.append(rom)
            continue
        rom_platform = normalize_external_platform(
            rom.get("platform_slug") or rom.get("platform_name")
        )
        if rom_platform is None or rom_platform in external_platforms:
            matched.append(rom)
    return matched


def match_local_for_romm(
    rom_title: str,
    rom_platform_slug: str | None,
    rom_platform_name: str | None,
    owned_index: OwnedLibraryIndex,
) -> list[OwnedEntry]:
    title_matches = owned_index.find_title_matches(rom_title)
    if not title_matches:
        return []
    rom_platform = normalize_external_platform(rom_platform_slug or rom_platform_name)
    if rom_platform is None:
        return title_matches
    return [
        entry
        for entry in title_matches
        if normalize_platform(entry.platform) == rom_platform
    ]


def summarize_owned_devices(entries: list[OwnedEntry]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for entry in entries:
        bucket = grouped.get(entry.device_id)
        if bucket is None:
            bucket = {
                "device_id": entry.device_id,
                "device_name": entry.device_name,
                "platforms": [],
            }
            grouped[entry.device_id] = bucket
        if entry.platform not in bucket["platforms"]:
            bucket["platforms"].append(entry.platform)
    return list(grouped.values())
