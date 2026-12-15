from __future__ import annotations

from thormcp_hub.catalog import (
    FtsQuerySanitizer,
    RomFilenameNormalizer,
    igdb_platform_ids_for,
    normalize_igdb_platforms,
    normalize_platform,
)
from thormcp_hub.ownership import (
    OwnedEntry,
    OwnedLibraryIndex,
    match_local_for_igdb,
    match_local_for_romm,
    match_romm_for_igdb,
    summarize_owned_devices,
)


def test_platform_normalization_and_vendor_prefixes() -> None:
    assert normalize_platform("Nintendo SNES") == "snes"
    assert normalize_platform("PC Engine CD") == "pcenginecd"
    assert normalize_platform("pce-cd") == "pcenginecd"
    assert normalize_platform("Atari 2600") == "atari2600"
    assert normalize_platform("Atari 5200") == "atari5200"
    assert normalize_platform("Atari 7800") == "atari7800"
    assert igdb_platform_ids_for("snes") == (19, 58)
    assert "snes" in normalize_igdb_platforms([19], ["Super Nintendo Entertainment System"])


def test_rom_filename_normalizer_and_fts_sanitizer() -> None:
    assert (
        RomFilenameNormalizer.clean_display_title("Legend of Zelda, The (USA) [Rev 1]-decrypted.3ds")
        == "Legend of Zelda, The"
    )
    assert (
        RomFilenameNormalizer.normalize_for_matching("The Legend of Zelda - Link's Awakening (USA)")
        == "legend of zelda link s awakening"
    )
    assert (
        FtsQuerySanitizer.to_prefix_match_query("zelda: link AND mario's")
        == "zelda* link* mario* s*"
    )
    assert FtsQuerySanitizer.to_prefix_match_query("AND OR NOT") is None


def test_multidevice_platform_aware_ownership_matching() -> None:
    entries = [
        OwnedEntry(
            device_id="thor-1",
            device_name="AYN Thor",
            normalized_title="super mario world",
            platform="snes",
        ),
        OwnedEntry(
            device_id="thor-1",
            device_name="AYN Thor",
            normalized_title="super mario advance 2 super mario world",
            platform="gba",
        ),
        OwnedEntry(
            device_id="odin-2",
            device_name="Odin 2",
            normalized_title="super mario world",
            platform="snes",
        ),
    ]
    idx = OwnedLibraryIndex(entries)

    # SNES IGDB entry matches both devices on snes.
    snes_matches = match_local_for_igdb(
        title="Super Mario World",
        platform_ids=[19],
        platform_names=["SNES"],
        owned_index=idx,
    )
    devices = summarize_owned_devices(snes_matches)
    assert len(devices) == 2
    assert {d["device_id"] for d in devices} == {"thor-1", "odin-2"}

    # GBA bootleg/variant must NOT false-positive on SNES ownership.
    genesis_hack_matches = match_local_for_igdb(
        title="Super Mario World",
        platform_ids=[29],
        platform_names=["Sega Mega Drive/Genesis"],
        owned_index=idx,
    )
    assert genesis_hack_matches == []

    # Subtitle token-set match for GBA Super Mario Advance 2.
    gba_matches = match_local_for_igdb(
        title="Super Mario World: Super Mario Advance 2",
        platform_ids=[24],
        platform_names=["Game Boy Advance"],
        owned_index=idx,
    )
    assert len(gba_matches) == 1
    assert gba_matches[0].device_id == "thor-1"
    assert gba_matches[0].platform == "gba"

    # RomM cross-check respects platform slug.
    romm_matches = match_local_for_romm(
        rom_title="Super Mario World",
        rom_platform_slug="gba",
        rom_platform_name="Game Boy Advance",
        owned_index=idx,
    )
    assert romm_matches == []
    assert match_romm_for_igdb(
        "Super Mario World",
        [19],
        ["SNES"],
        [{"title": "Super Mario World", "platform_slug": "snes"}],
    )
