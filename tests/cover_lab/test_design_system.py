"""Tests for Cover Design System V1 schema, SIL OFL font bundle, and APCA contrast invariants."""

from __future__ import annotations

import json

from src.cover_lab.design_system import CoverDesignSystem, apca_contrast_lc
from src.cover_lab.paths import resolve_cover_lab_paths


def test_design_system_meets_v1_inventory_and_integrity() -> None:
    ds = CoverDesignSystem.load()
    assert len(ds.families) >= 8
    assert len(ds.compositions) >= 30
    assert len(ds.palettes) >= 25
    assert len(ds.typography_pairings) >= 12
    assert len(ds.graphic_components) >= 10
    assert len(ds.textures) >= 6
    assert len(ds.masking_modes) >= 6

    for comp in ds.compositions.values():
        assert comp.family_id in ds.families
        assert comp.texture_default in ds.textures
        assert comp.layering_mode in ds.masking_modes
        for pid in comp.default_palette_ids:
            assert pid in ds.palettes
        for tid in comp.default_typography_ids:
            assert tid in ds.typography_pairings


def test_all_palettes_pass_apca_perceptual_contrast() -> None:
    ds = CoverDesignSystem.load()
    for pal in ds.palettes.values():
        lc_ink = abs(apca_contrast_lc(pal.ink, pal.ground))
        lc_muted = abs(apca_contrast_lc(pal.muted_ink, pal.ground))
        assert lc_ink >= 60.0, f"{pal.id} ink APCA contrast too low: {lc_ink}"
        assert lc_muted >= 48.0, f"{pal.id} muted APCA contrast too low: {lc_muted}"


def test_commercial_ofl_fonts_and_pinterest_analysis_exist() -> None:
    paths = resolve_cover_lab_paths()
    manifest_path = paths.fonts_dir / "FONT_MANIFEST.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest) >= 20
    for item in manifest:
        assert item["commercial_use"] is True
        assert "OFL" in item["license"]
        assert (paths.fonts_dir / item["file"]).is_file()

    assert paths.pinterest_analysis_path.is_file()
    pin_data = json.loads(paths.pinterest_analysis_path.read_text(encoding="utf-8"))
    assert len(pin_data["reference_clusters"]) >= 5
    assert pin_data["access_report"]["anti_copy_policy"]
