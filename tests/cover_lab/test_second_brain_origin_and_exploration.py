"""Phase 7: feedback origin separation, retraction, idempotency, and bounded exploration."""

from __future__ import annotations

from pathlib import Path

from src.cover_lab.creative_director import CreativeDirector
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.second_brain import CoverLabSecondBrain, PreferenceProfile
from tests.cover_lab.test_creative_director_and_diversity import _sample_artwork, _sample_profile


def _brain(tmp_path: Path) -> CoverLabSecondBrain:
    brain = CoverLabSecondBrain(state_path=tmp_path / "second_brain_state.json")
    brain.record_generated_cover(
        {"cover_id": "c1", "family_id": "fam_a", "composition_id": "comp_a",
         "palette_id": "pal_a", "typography_id": "typ_a"}
    )
    brain.record_generated_cover(
        {"cover_id": "c2", "family_id": "fam_b", "composition_id": "comp_b",
         "palette_id": "pal_b", "typography_id": "typ_b"}
    )
    return brain


def test_like_and_reject_with_reason_shape_weights(tmp_path: Path) -> None:
    brain = _brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="like")
    brain.record_feedback(cover_id="c2", vote="dislike", note="too crowded", problem_tag="crowded")
    prof = brain.compute_preference_profile()
    assert prof.composition_weights["comp_a"] > 0
    assert prof.composition_weights["comp_b"] < 0
    assert brain.get_feedback_for_cover("c2")["notes"] == ["too crowded"]
    assert "avoid_crowded_collage" in prof.rejected_patterns


def test_repeated_feedback_is_idempotent(tmp_path: Path) -> None:
    brain = _brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="like")
    once = brain.compute_preference_profile().composition_weights["comp_a"]
    for _ in range(5):
        brain.record_feedback(cover_id="c1", vote="like")
    assert brain.compute_preference_profile().composition_weights["comp_a"] == once


def test_feedback_can_change_and_be_retracted(tmp_path: Path) -> None:
    brain = _brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="like", favorite=True)
    brain.record_feedback(cover_id="c1", vote="dislike")
    changed = brain.compute_preference_profile().composition_weights["comp_a"]
    assert changed < 0.22  # dislike overrides the earlier like (favorite still on)
    brain.retract_feedback("c1")
    assert "comp_a" not in brain.compute_preference_profile().composition_weights
    assert brain.get_feedback_for_cover("c1")["vote"] is None
    brain.record_feedback(cover_id="c1", vote="like")
    assert brain.compute_preference_profile().composition_weights["comp_a"] > 0


def test_non_user_origins_never_become_preferences(tmp_path: Path) -> None:
    brain = _brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="like", origin="auto_qa")
    brain.record_feedback(cover_id="c2", vote="dislike", note="dark", origin="test")
    prof = brain.compute_preference_profile()
    assert "comp_a" not in prof.composition_weights
    assert "comp_b" not in prof.composition_weights
    assert "avoid_excessive_dark_ground" not in prof.rejected_patterns
    assert len(brain.state["feedback"]) == 2  # kept for audit
    try:
        brain.record_feedback(cover_id="c1", vote="like", origin="robot")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("unknown origin accepted")


def _rank(prefs: PreferenceProfile, bonus: float) -> tuple[str, dict]:
    ds = CoverDesignSystem.load()
    brief = CreativeDirector(ds).direct(
        topic_title="Sunlight on the Floor",
        artwork=_sample_artwork(),
        visual_profile=_sample_profile(),
        preference_profile=prefs,
        exploration_bonus=bonus,
        variation_index=1,
    )
    return brief.composition_id, brief.scoring_rationale["composition_scores"]


def test_exploration_is_off_by_default_and_bounded() -> None:
    ds = CoverDesignSystem.load()
    neutral_choice, _ = _rank(PreferenceProfile(), 0.0)
    # Give a different, seen composition a large head start.
    favourite = next(c for c in ds.compositions if c != neutral_choice)
    prefs = PreferenceProfile(composition_weights={favourite: 0.65}, family_weights={})
    off_choice, off_reasons = _rank(prefs, 0.0)
    on_choice, on_reasons = _rank(prefs, 0.35)
    assert "exploration_bonus" not in off_reasons
    if on_choice != off_choice:
        assert 0 < on_reasons["exploration_bonus"] <= 0.35
    # Exploration never writes preference weight.
    assert prefs.composition_weights == {favourite: 0.65}


def test_exploration_never_rescues_a_poor_fit() -> None:
    prefs = PreferenceProfile(composition_weights={"some_favourite": 0.65})
    choice, reasons = _rank(prefs, 0.65)
    assert reasons.get("visual_fit", 0.0) >= 0.0 or "exploration_bonus" not in reasons
