"""Tests proving closed-loop Second Brain integration actually steers subsequent Creative Director choices."""

from __future__ import annotations

from pathlib import Path

from src.cover_lab.artwork_analysis import ArtworkVisualProfile
from src.cover_lab.artwork_bridge import ArtworkRecord
from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.second_brain import CoverLabSecondBrain


def _dummy_artwork() -> ArtworkRecord:
    return ArtworkRecord(
        canonical_id="nga_32589",
        title="Entrance to the Grand Canal from the Molo, Venice",
        artist="Canaletto",
        date_display="1742/1744",
        museum="National Gallery of Art",
        museum_url="",
        image_url="",
        rights_status="verified_open_usable",
    )


def _dummy_profile() -> ArtworkVisualProfile:
    return ArtworkVisualProfile(
        width=2000,
        height=1500,
        aspect_ratio=1.333,
        orientation="landscape",
        focal_xy=(0.5, 0.55),
        gaze_band_y=0.35,
        roi_boxes_norm=((0.1, 0.1, 0.4, 0.4), (0.5, 0.1, 0.8, 0.4), (0.1, 0.5, 0.4, 0.8), (0.5, 0.5, 0.8, 0.8)),
        calm_quadrant="top_left",
        calm_quadrant_luma=0.65,
        mean_luminance=0.58,
        contrast_std=0.19,
        tonal_key="mid_balanced",
        temperature="cool",
        saturation_mean=0.22,
        pigment_swatches=("#849CB4", "#B8B09E", "#4A463E", "#C9C0AE", "#2C3A48"),
        max_safe_zoom=2.7,
        dhash="0123456789abcdef",
        border_trimmed=False,
        subject_foreground_confidence=0.35,
    )


def test_second_brain_reads_existing_continuous_learning_preferences(tmp_path: Path) -> None:
    brain = CoverLabSecondBrain(state_path=tmp_path / "sb.json")
    cl_rules = brain.read_continuous_learning_preferences()
    rule_ids = {r["id"] for r in cl_rules}
    assert "PREF-001" in rule_ids  # English viewer copy
    assert "PREF-004" in rule_ids  # Zero em-dashes


def test_feedback_closed_loop_shifts_subsequent_creative_director_decisions(tmp_path: Path) -> None:
    ds = CoverDesignSystem.load()
    director = CreativeDirector(ds)
    state_file = tmp_path / "sb_closed_loop.json"
    brain = CoverLabSecondBrain(state_path=state_file)
    art = _dummy_artwork()
    prof = _dummy_profile()

    # Record strong positive preference for archival_spine + as_criterion_vertical_spine + pine_forest
    for idx in range(3):
        cid = f"liked-{idx}"
        brain.record_generated_cover(
            {
                "cover_id": cid,
                "family_id": "archival_spine",
                "composition_id": "as_criterion_vertical_spine",
                "palette_id": "pine_forest",
                "typography_id": "bebas_cormorant_cinema",
                "crop_mode": "balanced_plate",
            }
        )
        brain.record_feedback(
            cover_id=cid,
            vote="like",
            rating=5,
            favorite=True,
            note="Love the Criterion vertical spine proportions.",
        )

    # Reload from disk to prove persistence across sessions
    reloaded = CoverLabSecondBrain(state_path=state_file)
    profile = reloaded.compute_preference_profile()
    assert profile.family_weights["archival_spine"] > 0.5
    assert profile.composition_weights["as_criterion_vertical_spine"] > 0.5
    assert profile.palette_weights["pine_forest"] > 0.5

    brief_after_like = director.direct(
        topic_title="Venetian Archival Architecture",
        artwork=art,
        visual_profile=prof,
        preference_profile=profile,
        recent_covers=[],
    )
    assert brief_after_like.family_id == "archival_spine"
    assert brief_after_like.second_brain_influence["family_weight"] > 0.5

    # Now record strong negative feedback against archival_spine & dark grounds
    for idx in range(3):
        cid = f"disliked-{idx}"
        reloaded.record_generated_cover(
            {
                "cover_id": cid,
                "family_id": "archival_spine",
                "composition_id": "as_criterion_vertical_spine",
                "palette_id": "obsidian_matte",
                "typography_id": "bebas_cormorant_cinema",
                "crop_mode": "balanced_plate",
            }
        )
        reloaded.record_feedback(
            cover_id=cid,
            vote="dislike",
            rating=1,
            favorite=False,
            note="Too dark and repetitive, avoid dark grounds.",
            problem_tag="too_dark",
        )

    # Also clear previous likes by downvoting them
    for idx in range(3):
        reloaded.record_feedback(cover_id=f"liked-{idx}", vote="dislike", rating=1, favorite=False)

    shifted_profile = reloaded.compute_preference_profile()
    assert shifted_profile.family_weights["archival_spine"] < 0
    assert "avoid_excessive_dark_ground" in shifted_profile.rejected_patterns
    assert "too_dark" in shifted_profile.recurring_issues

    brief_after_dislike = director.direct(
        topic_title="Venetian Archival Architecture",
        artwork=art,
        visual_profile=prof,
        preference_profile=shifted_profile,
        recent_covers=[],
    )
    assert brief_after_dislike.family_id != "archival_spine"
    assert ds.palettes[brief_after_dislike.palette_id].luminance_mode != "dark"
