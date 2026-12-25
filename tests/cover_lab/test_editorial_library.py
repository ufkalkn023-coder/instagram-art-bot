"""Regression tests for the Phase 6 parametric editorial library (no browser needed)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.cover_lab.creative_director import CreativeDirector, suitability_fit
from src.cover_lab.design_system import CoverDesignSystem, apca_contrast_lc
from src.cover_lab.layouts import PreparedAssets, render_cover_html
from src.cover_lab.layouts_editorial import (
    EDITORIAL_LAYOUTS,
    EditorialContext,
    balanced_lines,
    hl_size,
    readable_field,
    word_groups,
)

DS = CoverDesignSystem.load()
PARAMETRIC_PHASES = {"phase6", "phase6_1"}
PHASE6 = [c for c in DS.raw["compositions"] if c.get("library_phase") in PARAMETRIC_PHASES]
REJECTED = {r["id"] for r in DS.raw.get("rejected_prototypes", [])}


def _profile(**over):
    base = dict(
        width=1200, height=1500, aspect_ratio=0.8, orientation="portrait", focal_xy=(0.5, 0.4),
        gaze_band_y=0.3, roi_boxes_norm=((0.3, 0.2, 0.6, 0.5),) * 4, calm_quadrant="top_left",
        calm_quadrant_luma=0.4, mean_luminance=0.4, contrast_std=0.15, tonal_key="mid_balanced",
        temperature="warm", saturation_mean=0.18, pigment_swatches=("#2B2622", "#7D6A54", "#A99375", "#B8321F", "#C9BCAA"),
        max_safe_zoom=2.0, dhash="0" * 16, border_trimmed=False, subject_foreground_confidence=0.5,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _brief(headline: str):
    return SimpleNamespace(
        headline=headline, subline="Jan Weenix, 1714", artist="Jan Weenix", museum="Rijksmuseum, Amsterdam",
        kicker="VISUAL INDEX", artwork_id="rijksmuseum_SK-A-462", artwork_date="1714",
        artwork_title="Hunting and Fruit Still Life next to a Garden Vase",
    )


def test_every_phase6_composition_has_an_engine_and_rejected_ones_are_gone() -> None:
    assert PHASE6, "phase 6 compositions missing from design system"
    for comp in PHASE6:
        assert comp["layout_engine"] in EDITORIAL_LAYOUTS
    assert set(EDITORIAL_LAYOUTS) == {c["layout_engine"] for c in PHASE6}
    assert not REJECTED & set(DS.compositions)
    assert not REJECTED & set(EDITORIAL_LAYOUTS)


@pytest.mark.parametrize("comp_id", [c["id"] for c in PHASE6])
@pytest.mark.parametrize("headline", ["Quiet Rooms", "Why Dutch Painters Loved Winter Ice So Much"])
@pytest.mark.parametrize("aspect", [0.44, 0.8, 1.6])
def test_engines_build_markup_for_any_headline_and_aspect(comp_id: str, headline: str, aspect: float) -> None:
    comp = DS.compositions[comp_id]
    ctx = EditorialContext(
        brief=_brief(headline), comp=comp, palette=DS.palettes[comp.default_palette_ids[0]],
        typo=DS.typography_pairings[comp.default_typography_ids[0]], profile=_profile(aspect_ratio=aspect),
        assets=PreparedAssets(main_uri="file:///x.jpg", roi_uris=["file:///r.jpg"] * 4, strip_uris=["file:///s.jpg"] * 3),
    )
    css, body = EDITORIAL_LAYOUTS[comp.layout_engine](ctx)
    assert 'data-role="headline"' in body and 'data-role="brand"' in body
    assert "—" not in body and "–" not in body
    assert "font-synthesis: none" in css


@pytest.mark.parametrize("date, year, undated", [("1714", "1714", False), ("c. 1479\u20131425 BCE", "", False),
                                                 ("19th century", "", False), ("n.d.", "", True), ("", "", True)])
def test_a_cover_prints_only_a_real_ce_year_and_calls_no_dated_work_undated(date: str, year: str, undated: bool) -> None:
    comp = next(DS.compositions[c["id"]] for c in PHASE6 if c["layout_engine"] == "ac_mounted_proof")
    brief = _brief("Quiet Rooms")
    brief.artwork_date = date
    ctx = EditorialContext(
        brief=brief, comp=comp, palette=DS.palettes[comp.default_palette_ids[0]],
        typo=DS.typography_pairings[comp.default_typography_ids[0]], profile=_profile(),
        assets=PreparedAssets(main_uri="file:///x.jpg", roi_uris=["file:///r.jpg"] * 4, strip_uris=["file:///s.jpg"] * 3),
    )
    _, body = EDITORIAL_LAYOUTS["ac_mounted_proof"](ctx)
    assert ctx.year == year and ("UNDATED" in body) is undated
    assert ('class="proof mono"' in body) is bool(year or undated)


def test_headline_size_never_drops_below_minimum_after_repair_scale() -> None:
    assert hl_size("A very long headline that keeps going on and on", 100, 60, scale=0.74) >= 60
    assert hl_size("Short", 100, 60) == 100


def test_line_breaks_never_end_on_a_weak_word() -> None:
    lines = balanced_lines("The Woman Who Watched the Painter Work", 3)
    assert all(ln.split()[-1].lower() not in {"the", "of", "a"} for ln in lines[:-1])
    assert word_groups("Water as a Mirror") == ["Water", "as a Mirror"]


@pytest.mark.parametrize("bg", ["#7D6A54", "#A99375", "#5A5A5A", "#C4B07A"])
def test_sampled_fields_are_corrected_until_text_passes_apca(bg: str) -> None:
    field, ink = readable_field(bg, 64)
    assert abs(apca_contrast_lc(ink, field)) >= 64


def test_new_palettes_and_pairings_meet_contrast_and_license_rules() -> None:
    for pal in DS.raw["palettes"]:
        if pal.get("library_phase") == "phase6" or pal["id"].startswith(("sh_", "cn_", "sy_", "ty_", "nm_", "ad_")):
            assert abs(pal["apca_ink_on_ground"]) >= 62
            assert abs(pal["apca_muted_on_ground"]) >= 45
    for typo in DS.typography_pairings.values():
        assert typo.license == "SIL OFL 1.1"


def test_suitability_rules_steer_away_from_failure_cases() -> None:
    horizon = DS.compositions["ql_horizon_low"]
    pts_portrait, parts = suitability_fit(horizon, _profile(orientation="portrait", aspect_ratio=0.8), "Quiet Rooms")
    pts_land, _ = suitability_fit(horizon, _profile(orientation="landscape", aspect_ratio=1.6), "Quiet Rooms")
    assert pts_portrait < -0.5 and "orientation_avoided" in parts
    assert pts_land > pts_portrait
    mosaic = DS.compositions["lt_word_mosaic"]
    pts_long, parts = suitability_fit(mosaic, _profile(), "Why Dutch Painters Loved Winter Ice So Much Indeed")
    assert "headline_too_long" in parts and pts_long < 0
    # V1 compositions declare no rules and are unaffected.
    assert suitability_fit(DS.compositions["lt_dual_knockout_bridge"], _profile(), "Quiet Rooms") == (0.0, {})


def test_typography_lock_keeps_one_type_voice() -> None:
    director = CreativeDirector(DS)
    comp = DS.compositions["bs_spec_sheet"]
    for i in range(8):
        typo = director._select_typography(
            comp=comp, story_moods={"bold", "quiet", "poetic"}, prefs=SimpleNamespace(typography_weights={}),
            history=[], seed_key=f"seed{i}",
        )
        assert typo.id in comp.default_typography_ids


def test_harmony_hint_moves_palette_choice_toward_inner_slide_ground() -> None:
    director = CreativeDirector(DS)
    comp = DS.compositions["mc_plate_label"]
    prefs = SimpleNamespace(palette_weights={}, rejected_patterns=[])
    kwargs = dict(comp=comp, story_moods=set(), visual_profile=_profile(), prefs=prefs, history=[], exclude_palettes=set())
    from src.cover_lab.design_system import color_distance_lab_approx

    target = "#F2EDE2"
    hits_with = hits_without = 0
    for i in range(12):
        a = director._select_palette(seed_key=f"s{i}", harmony_hex=target, **kwargs)
        b = director._select_palette(seed_key=f"s{i}", **kwargs)
        hits_with += color_distance_lab_approx(a.ground, target) < 0.12
        hits_without += color_distance_lab_approx(b.ground, target) < 0.12
    assert hits_with >= hits_without


@pytest.mark.parametrize("comp_id", sorted(DS.compositions))
def test_no_cover_prints_our_own_record_code(comp_id: str) -> None:
    """Covers once showed "AF-WIKIDATA_Q", the first letters of our database id, as if it were a museum number."""
    comp = DS.compositions[comp_id]
    brief = _brief("Quiet Rooms")
    brief.artwork_id, brief.headline_lines, brief.italic_connector = "wikidata_Q1764395", ["Quiet", "Rooms"], ""
    brief.texture_id = "cotton_paper"
    palette, typo = DS.palettes[comp.default_palette_ids[0]], DS.typography_pairings[comp.default_typography_ids[0]]
    html = render_cover_html(brief=brief, comp=comp, palette=palette, typo=typo,
                             visual_profile=_profile(aspect_ratio=1.3), fonts_dir=Path("."), legacy_fonts_dir=Path("."),
                             assets=PreparedAssets(main_uri="file:///x.jpg", roi_uris=["file:///r.jpg"] * 4,
                                                   strip_uris=["file:///s.jpg"] * 12))
    assert "WIKIDATA" not in html.upper() and "AF-" not in html


def test_the_taped_print_stamp_shows_the_year_or_nothing() -> None:
    comp = next(DS.compositions[c["id"]] for c in PHASE6 if c["layout_engine"] == "ac_taped_print")
    for date, stamp in (("c. 1670", "<span>1670</span>"), ("19th century", None)):
        brief = _brief("Quiet Rooms")
        brief.artwork_date = date
        ctx = EditorialContext(
            brief=brief, comp=comp, palette=DS.palettes[comp.default_palette_ids[0]],
            typo=DS.typography_pairings[comp.default_typography_ids[0]], profile=_profile(),
            assets=PreparedAssets(main_uri="file:///x.jpg", roi_uris=["file:///r.jpg"] * 4, strip_uris=["file:///s.jpg"] * 3))
        _, body = EDITORIAL_LAYOUTS["ac_taped_print"](ctx)
        assert (stamp in body) if stamp else ('class="stamp' not in body)
