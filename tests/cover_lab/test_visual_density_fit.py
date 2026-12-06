"""Visual density / negative space / focal signals used by the Creative Director."""

from __future__ import annotations

from dataclasses import replace

from src.cover_lab.artwork_analysis import ArtworkVisualProfile
from src.cover_lab.creative_director import visual_density_fit
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.paths import resolve_cover_lab_paths


def _profile(**overrides) -> ArtworkVisualProfile:
    base = ArtworkVisualProfile(
        width=1200, height=1500, aspect_ratio=0.8, orientation="portrait", focal_xy=(0.5, 0.45),
        gaze_band_y=0.3, roi_boxes_norm=((0.1, 0.1, 0.5, 0.5),), calm_quadrant="top_left",
        calm_quadrant_luma=0.4, mean_luminance=0.45, contrast_std=0.16, tonal_key="mid_balanced",
        temperature="warm", saturation_mean=0.18, pigment_swatches=("#aa3322",), max_safe_zoom=2.0,
        dhash="0" * 16, border_trimmed=False, subject_foreground_confidence=0.3,
    )
    return replace(base, **overrides)


def _ds() -> CoverDesignSystem:
    return CoverDesignSystem.load(resolve_cover_lab_paths().design_system_path)


def test_busy_artwork_avoids_fragmenting_collage_and_prefers_room() -> None:
    ds = _ds()
    busy = _profile(contrast_std=0.26, saturation_mean=0.34)
    collage, _ = visual_density_fit(ds.compositions["fd_multi_scale_collage"], busy)
    roomy, _ = visual_density_fit(ds.compositions["qe_monograph_plate"], busy)
    assert collage < 0 < roomy


def test_flat_artwork_avoids_macro_zoom() -> None:
    ds = _ds()
    flat = _profile(contrast_std=0.08, tonal_key="low_contrast")
    macro, parts = visual_density_fit(ds.compositions["fd_extreme_closeup_overlay"], flat)
    assert macro < 0 and "flat_macro" in parts


def test_edge_focal_point_penalises_tight_centred_crop() -> None:
    ds = _ds()
    edge = _profile(focal_xy=(0.08, 0.5))
    score, parts = visual_density_fit(ds.compositions["lt_glyph_aperture_mask"], edge)
    assert "edge_focus_tight_crop" in parts and score < 0


def test_detail_loss_crops_need_a_stronger_story_fit() -> None:
    ds = _ds()
    profile = _profile()
    macro, parts = visual_density_fit(ds.compositions["fd_extreme_closeup_overlay"], profile)
    plate, _ = visual_density_fit(ds.compositions["qe_monograph_plate"], profile)
    assert "detail_loss_risk" in parts and macro < plate


def test_layer_split_never_ends_a_display_line_on_a_connector() -> None:
    from src.cover_lab.creative_director import split_headline_for_layers

    for headline in ("Socrates and Ancient Philosophers", "Boulevards and Urban Flaneurs",
                     "Loneliness and Quiet Solitude in Painting"):
        lines, _ = split_headline_for_layers(headline)
        assert lines[0].split()[-1].lower() not in {"and", "or", "the", "of", "in", "a"}
