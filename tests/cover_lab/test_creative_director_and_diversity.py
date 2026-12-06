"""Tests for story-driven Creative Director, multi-option divergence, and diversity anti-repetition."""

from __future__ import annotations

from src.cover_lab.artwork_analysis import ArtworkVisualProfile
from src.cover_lab.artwork_bridge import ArtworkRecord
from src.cover_lab.creative_director import (
    CreativeDirector,
    sanitize_editorial_headline,
)
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.diversity import evaluate_candidate_diversity


def _sample_artwork(artist: str = "Vilhelm Hammershøi", cid: str = "smk_KMS3696") -> ArtworkRecord:
    return ArtworkRecord(
        canonical_id=cid,
        title="Interior in Strandgade, Sunlight on the Floor",
        artist=artist,
        date_display="1901",
        museum="Statens Museum for Kunst",
        museum_url="",
        image_url="",
        rights_status="verified_open_usable",
    )


def _sample_profile() -> ArtworkVisualProfile:
    return ArtworkVisualProfile(
        width=2200,
        height=1900,
        aspect_ratio=1.158,
        orientation="landscape",
        focal_xy=(0.48, 0.56),
        gaze_band_y=0.34,
        roi_boxes_norm=((0.1, 0.1, 0.4, 0.4), (0.5, 0.1, 0.8, 0.4), (0.1, 0.5, 0.4, 0.8), (0.5, 0.5, 0.8, 0.8)),
        calm_quadrant="top_left",
        calm_quadrant_luma=0.52,
        mean_luminance=0.50,
        contrast_std=0.17,
        tonal_key="mid_balanced",
        temperature="neutral",
        saturation_mean=0.12,
        pigment_swatches=("#9C9C9C", "#545448", "#D0CCC2", "#2C2B28", "#7A7870"),
        max_safe_zoom=2.8,
        dhash="1122334455667788",
        border_trimmed=False,
        subject_foreground_confidence=0.40,
    )


def test_headline_sanitizer_strips_em_dashes_and_ai_slop() -> None:
    cleaned = sanitize_editorial_headline("— Silence — A Window Into the Past —")
    assert "—" not in cleaned
    assert "–" not in cleaned
    assert "window into the past" not in cleaned.lower()


def test_creative_director_does_not_lock_artist_to_single_family() -> None:
    ds = CoverDesignSystem.load()
    director = CreativeDirector(ds)
    art = _sample_artwork()
    prof = _sample_profile()

    b1 = director.direct(
        topic_title="Painting Silence in Empty Rooms",
        description="Quiet contemplative solitude inside domestic walls",
        artwork=art,
        visual_profile=prof,
    )
    b2 = director.direct(
        topic_title="Why Architecture Rebels Against Warmth",
        description="Provocative bold contrast and urgent modern tension",
        artwork=art,
        visual_profile=prof,
        recent_covers=[
            {
                "family_id": b1.family_id,
                "composition_id": b1.composition_id,
                "palette_id": b1.palette_id,
                "typography_id": b1.typography_id,
                "crop_mode": b1.crop_mode,
            }
        ],
    )
    assert b1.family_id != b2.family_id
    assert b1.composition_id != b2.composition_id
    assert "—" not in b1.headline and "—" not in b2.headline


def test_direct_multiple_options_produces_four_divergent_directions() -> None:
    ds = CoverDesignSystem.load()
    director = CreativeDirector(ds)
    options = director.direct_multiple_options(
        topic_title="The Meaning of Red in Painting",
        artwork=_sample_artwork("Claude Monet", "cleveland_135382"),
        visual_profile=_sample_profile(),
        count=4,
    )
    assert len(options) == 4
    assert len({o.family_id for o in options}) == 4
    assert len({o.composition_id for o in options}) == 4
    assert len({o.palette_id for o in options}) == 4


def test_diversity_blocks_inner_slide_artwork_duplication() -> None:
    ds = CoverDesignSystem.load()
    ev = evaluate_candidate_diversity(
        design_system=ds,
        recent_covers=[],
        family_id="color_block",
        composition_id="cb_vermilion_aperture",
        palette_id="vermilion_chalk",
        typography_id="bodoni_inter_classic",
        crop_mode="focal_window",
        headline_pattern="concise_poetic",
        artwork_id="nga_32589",
        inner_slide_artwork_ids={"nga_32589", "met_435844"},
    )
    assert any("artwork_already_in_inner_slides" in r for r in ev.blocked_reasons)
    assert ev.penalty >= 5.0
