from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class PlatformInfo:
    slug: str
    display_name: str
    aliases: frozenset[str]
    igdb_platform_ids: tuple[int, ...]


PLATFORMS: tuple[PlatformInfo, ...] = (
    PlatformInfo(
        slug="nes",
        display_name="NES / Famicom",
        aliases=frozenset({"nes", "fc", "famicom", "fds", "nintendo", "nintendo entertainment system"}),
        igdb_platform_ids=(18, 99),
    ),
    PlatformInfo(
        slug="snes",
        display_name="Super Nintendo",
        aliases=frozenset({
            "snes",
            "sfc",
            "superfamicom",
            "super nintendo",
            "super nes",
            "super nintendo entertainment system",
        }),
        igdb_platform_ids=(19, 58),
    ),
    PlatformInfo(
        slug="gb",
        display_name="Game Boy",
        aliases=frozenset({"gb", "gameboy", "game boy", "dmg"}),
        igdb_platform_ids=(33,),
    ),
    PlatformInfo(
        slug="gbc",
        display_name="Game Boy Color",
        aliases=frozenset({"gbc", "gameboycolor", "game boy color"}),
        igdb_platform_ids=(22,),
    ),
    PlatformInfo(
        slug="gba",
        display_name="Game Boy Advance",
        aliases=frozenset({"gba", "gameboyadvance", "game boy advance"}),
        igdb_platform_ids=(24,),
    ),
    PlatformInfo(
        slug="nds",
        display_name="Nintendo DS",
        aliases=frozenset({"nds", "ds", "nintendods", "nintendo ds", "dsi"}),
        igdb_platform_ids=(20, 159),
    ),
    PlatformInfo(
        slug="3ds",
        display_name="Nintendo 3DS",
        aliases=frozenset({"3ds", "n3ds", "nintendo3ds", "nintendo 3ds", "citra", "azahar"}),
        igdb_platform_ids=(37, 137),
    ),
    PlatformInfo(
        slug="n64",
        display_name="Nintendo 64",
        aliases=frozenset({"n64", "nintendo64", "nintendo 64", "64dd"}),
        igdb_platform_ids=(4,),
    ),
    PlatformInfo(
        slug="gc",
        display_name="GameCube",
        aliases=frozenset({"gc", "ngc", "gamecube", "nintendo gamecube"}),
        igdb_platform_ids=(21,),
    ),
    PlatformInfo(
        slug="wii",
        display_name="Wii",
        aliases=frozenset({"wii", "nintendo wii"}),
        igdb_platform_ids=(5,),
    ),
    PlatformInfo(
        slug="wiiu",
        display_name="Wii U",
        aliases=frozenset({"wiiu", "wii u", "cemu"}),
        igdb_platform_ids=(41,),
    ),
    PlatformInfo(
        slug="switch",
        display_name="Nintendo Switch",
        aliases=frozenset({"switch", "ns", "nx", "nintendo switch"}),
        igdb_platform_ids=(130,),
    ),
    PlatformInfo(
        slug="psx",
        display_name="PlayStation",
        aliases=frozenset({"psx", "ps1", "psone", "playstation", "ps"}),
        igdb_platform_ids=(7,),
    ),
    PlatformInfo(
        slug="ps2",
        display_name="PlayStation 2",
        aliases=frozenset({"ps2", "playstation2", "playstation 2", "pcsx2", "aethersx2"}),
        igdb_platform_ids=(8,),
    ),
    PlatformInfo(
        slug="psp",
        display_name="PlayStation Portable",
        aliases=frozenset({"psp", "playstation portable", "ppsspp"}),
        igdb_platform_ids=(38,),
    ),
    PlatformInfo(
        slug="vita",
        display_name="PlayStation Vita",
        aliases=frozenset({"vita", "psvita", "ps vita", "playstation vita", "vita3k"}),
        igdb_platform_ids=(46,),
    ),
    PlatformInfo(
        slug="genesis",
        display_name="Sega Genesis / Mega Drive",
        aliases=frozenset({"genesis", "megadrive", "md", "sega genesis", "sega mega drive"}),
        igdb_platform_ids=(29,),
    ),
    PlatformInfo(
        slug="sms",
        display_name="Sega Master System",
        aliases=frozenset({"sms", "mastersystem", "master system", "sega master system"}),
        igdb_platform_ids=(64,),
    ),
    PlatformInfo(
        slug="gamegear",
        display_name="Game Gear",
        aliases=frozenset({"gg", "gamegear", "game gear"}),
        igdb_platform_ids=(35,),
    ),
    PlatformInfo(
        slug="segacd",
        display_name="Sega CD / Mega-CD",
        aliases=frozenset({"segacd", "sega-cd", "megacd", "mega-cd"}),
        igdb_platform_ids=(78,),
    ),
    PlatformInfo(
        slug="saturn",
        display_name="Sega Saturn",
        aliases=frozenset({"saturn", "sega saturn"}),
        igdb_platform_ids=(32,),
    ),
    PlatformInfo(
        slug="dreamcast",
        display_name="Dreamcast",
        aliases=frozenset({"dc", "dreamcast", "sega dreamcast"}),
        igdb_platform_ids=(23,),
    ),
    PlatformInfo(
        slug="arcade",
        display_name="Arcade / MAME / FBNeo",
        aliases=frozenset({"arcade", "mame", "fbneo", "fba", "cps1", "cps2", "cps3", "naomi", "atomiswave"}),
        igdb_platform_ids=(52,),
    ),
    PlatformInfo(
        slug="neogeo",
        display_name="Neo Geo",
        aliases=frozenset({"neogeo", "neo-geo", "neo geo", "aes", "mvs", "ngp", "ngpc"}),
        igdb_platform_ids=(80, 79, 136),
    ),
    PlatformInfo(
        slug="pcengine",
        display_name="PC Engine / TurboGrafx-16",
        aliases=frozenset({"pcengine", "pce", "tg16", "turbografx", "turbografx-16"}),
        igdb_platform_ids=(86,),
    ),
    PlatformInfo(
        slug="pcenginecd",
        display_name="PC Engine CD / TurboGrafx-CD",
        aliases=frozenset({
            "pcenginecd",
            "pcecd",
            "pce-cd",
            "tg16cd",
            "tgcd",
            "turbografx-cd",
            "turbografxcd",
            "pc engine cd",
            "supergrafx",
        }),
        igdb_platform_ids=(150,),
    ),
    PlatformInfo(
        slug="atari2600",
        display_name="Atari 2600",
        aliases=frozenset({"atari2600", "atari 2600", "a2600", "2600", "vcs", "atari vcs"}),
        igdb_platform_ids=(59,),
    ),
    PlatformInfo(
        slug="atari5200",
        display_name="Atari 5200",
        aliases=frozenset({"atari5200", "atari 5200", "a5200", "5200"}),
        igdb_platform_ids=(66,),
    ),
    PlatformInfo(
        slug="atari7800",
        display_name="Atari 7800",
        aliases=frozenset({"atari7800", "atari 7800", "a7800", "7800"}),
        igdb_platform_ids=(60,),
    ),
    PlatformInfo(
        slug="scummvm",
        display_name="ScummVM",
        aliases=frozenset({"scummvm", "scumm"}),
        igdb_platform_ids=(6, 13, 16),
    ),
    PlatformInfo(
        slug="dos",
        display_name="MS-DOS",
        aliases=frozenset({"dos", "dosbox", "ms-dos", "pcdos"}),
        igdb_platform_ids=(13, 6),
    ),
    PlatformInfo(
        slug="openmw",
        display_name="OpenMW / Morrowind",
        aliases=frozenset({"openmw", "omw", "morrowind"}),
        igdb_platform_ids=(6,),
    ),
    PlatformInfo(
        slug="pico8",
        display_name="PICO-8",
        aliases=frozenset({"pico8", "pico-8"}),
        igdb_platform_ids=(382,),
    ),
    PlatformInfo(
        slug="ps3",
        display_name="PlayStation 3",
        aliases=frozenset({"ps3", "playstation3", "playstation 3", "rpcs3", "rpcsx", "aps3e", "armsx3"}),
        igdb_platform_ids=(9,),
    ),
    PlatformInfo(
        slug="xbox",
        display_name="Xbox",
        aliases=frozenset({"xbox", "ogxbox", "og xbox", "xbox classic", "xemu", "hakux"}),
        igdb_platform_ids=(11,),
    ),
    PlatformInfo(
        slug="xbox360",
        display_name="Xbox 360",
        aliases=frozenset({"xbox360", "xbox 360", "x360", "360", "xenia", "xendroid"}),
        igdb_platform_ids=(12, 36),
    ),
    PlatformInfo(
        slug="windows",
        display_name="PC / Windows",
        aliases=frozenset({"windows", "win", "pc", "steam", "gamenative", "winlator"}),
        igdb_platform_ids=(6,),
    ),
    PlatformInfo(
        slug="ports",
        display_name="Ports / PortMaster",
        aliases=frozenset({"ports", "port", "portmaster", "starboard", "linux"}),
        igdb_platform_ids=(3, 6),
    ),
    PlatformInfo(
        slug="flash",
        display_name="Flash / J2ME / Scratch",
        aliases=frozenset({"flash", "swf", "swiff", "ruffle", "j2me", "scratch"}),
        igdb_platform_ids=(82,),
    ),
)

_ALIAS_MAP: dict[str, PlatformInfo] = {}
_IGDB_ID_TO_SLUGS: dict[int, set[str]] = {}
for _p in PLATFORMS:
    _ALIAS_MAP[_p.slug] = _p
    for _alias in _p.aliases:
        _ALIAS_MAP[_alias.lower()] = _p
    for _igdb_id in _p.igdb_platform_ids:
        _IGDB_ID_TO_SLUGS.setdefault(_igdb_id, set()).add(_p.slug)

_VENDOR_PREFIXES = (
    "nintendo ",
    "sony ",
    "sega ",
    "microsoft ",
    "atari ",
    "nec ",
    "snk ",
)


def find_platform(raw: str | None) -> PlatformInfo | None:
    if raw is None:
        return None
    cleaned = raw.strip().lower().replace("_", " ")
    if not cleaned:
        return None
    if cleaned in _ALIAS_MAP:
        return _ALIAS_MAP[cleaned]
    compact = cleaned.replace(" ", "").replace("-", "")
    if compact in _ALIAS_MAP:
        return _ALIAS_MAP[compact]

    for prefix in _VENDOR_PREFIXES:
        if cleaned.startswith(prefix):
            stripped = cleaned.removeprefix(prefix).lstrip("- ").strip()
            if stripped:
                if stripped in _ALIAS_MAP:
                    return _ALIAS_MAP[stripped]
                stripped_compact = stripped.replace(" ", "").replace("-", "")
                if stripped_compact in _ALIAS_MAP:
                    return _ALIAS_MAP[stripped_compact]
    return None


def normalize_platform(raw: str | None) -> str:
    trimmed = (raw or "").strip()
    if not trimmed:
        return "unknown"
    found = find_platform(trimmed)
    return found.slug if found is not None else trimmed.lower()


def igdb_platform_ids_for(raw: str | None) -> tuple[int, ...]:
    found = find_platform(raw)
    return found.igdb_platform_ids if found is not None else ()


def normalize_igdb_platforms(platform_ids: list[int], platform_names: list[str]) -> set[str]:
    result: set[str] = set()
    if platform_ids and len(platform_ids) == len(platform_names):
        for pid, raw_name in zip(platform_ids, platform_names):
            mapped = _IGDB_ID_TO_SLUGS.get(pid)
            if mapped:
                result.update(mapped)
            else:
                name = raw_name.strip()
                if name:
                    found = find_platform(name)
                    result.add(found.slug if found else f"external:{name.lower()}")
        return result

    for pid in platform_ids:
        if pid in _IGDB_ID_TO_SLUGS:
            result.update(_IGDB_ID_TO_SLUGS[pid])
    had_unmapped_id = any(pid not in _IGDB_ID_TO_SLUGS for pid in platform_ids)
    for raw_name in platform_names:
        name = raw_name.strip()
        if not name:
            continue
        found = find_platform(name)
        if found is not None:
            result.add(found.slug)
        elif not platform_ids or (had_unmapped_id and not result):
            result.add(f"external:{name.lower()}")
    return result


class RomFilenameNormalizer:
    _COMPOUND_EXTENSIONS = (".nkit.iso", ".nkit.gcz", ".p8.png", ".tar.gz")
    _PAREN_TAG_RE = re.compile(r"\s*\([^)]*\)")
    _BRACKET_TAG_RE = re.compile(r"\s*\[[^\]]*\]")
    _BRACE_TAG_RE = re.compile(r"\s*\{[^}]*\}")
    _DECRYPTED_SUFFIX_RE = re.compile(r"(?:\s*[-–—]\s*|\s+)decrypted$", re.IGNORECASE)
    _MULTI_SPACE_RE = re.compile(r"\s{2,}")
    _LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)
    _NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")

    @classmethod
    def strip_extension(cls, file_name: str) -> str:
        lower = file_name.lower()
        for ext in cls._COMPOUND_EXTENSIONS:
            if lower.endswith(ext):
                return file_name[: -len(ext)]
        dot = file_name.rfind(".")
        return file_name[:dot] if dot > 0 else file_name

    @classmethod
    def clean_display_title(cls, file_name_or_stem: str) -> str:
        stem = cls.strip_extension(file_name_or_stem)
        cleaned = stem.replace("_", " ")
        cleaned = cls._PAREN_TAG_RE.sub("", cleaned)
        cleaned = cls._BRACKET_TAG_RE.sub("", cleaned)
        cleaned = cls._BRACE_TAG_RE.sub("", cleaned)
        cleaned = cleaned.strip()
        cleaned = cls._DECRYPTED_SUFFIX_RE.sub("", cleaned)
        cleaned = cls._MULTI_SPACE_RE.sub(" ", cleaned).strip()
        return cleaned or stem.strip()

    @classmethod
    def normalize_for_matching(cls, title: str) -> str:
        cleaned = cls.clean_display_title(title).lower()
        cleaned = cleaned.replace("&", " and ")
        cleaned = cls._NON_ALNUM_RE.sub(" ", cleaned)
        cleaned = cls._MULTI_SPACE_RE.sub(" ", cleaned).strip()
        return cls._LEADING_ARTICLE_RE.sub("", cleaned).strip()


class FtsQuerySanitizer:
    _NON_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)
    _RESERVED = frozenset({"AND", "OR", "NOT", "NEAR"})

    @classmethod
    def to_prefix_match_query(cls, raw_query: str | None) -> str | None:
        if raw_query is None or not raw_query.strip():
            return None
        tokens: list[str] = []
        seen: set[str] = set()
        for part in cls._NON_TOKEN_RE.split(raw_query.strip()):
            tok = part.strip("_").strip().lower()
            if not tok or tok.upper() in cls._RESERVED or tok in seen:
                continue
            seen.add(tok)
            tokens.append(tok)
            if len(tokens) >= 12:
                break
        if not tokens:
            return None
        return " ".join(f"{tok}*" for tok in tokens)
