"""Phase 8: Studio review decisions reach Second Brain (origin=user) and editorial memory once."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.carousel_studio_server import CarouselStudioService, StudioError
from src.cover_lab.second_brain import CoverLabSecondBrain
from src.editorial_memory import EditorialMemory
from src.studio.review_feedback import StudioReviewFeedback
from tests.test_carousel_studio_server import _make_stub_generator

COVER = {"cover_id": "cov-1", "engine": "cover_lab", "family_id": "fam_a", "composition_id": "comp_a",
         "palette_id": "pal_a", "typography_id": "typ_a"}


def _setup(tmp_path: Path) -> tuple[CarouselStudioService, CoverLabSecondBrain, Path, str]:
    brain = CoverLabSecondBrain(state_path=tmp_path / "brain.json")
    brain.record_generated_cover({k: v for k, v in COVER.items() if k != "engine"})
    memory_path = tmp_path / "editorial_memory.json"
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=generator,
        on_withdraw=lambda manifest: {"local": {"withdrawn": [], "already_withdrawn": []}},
        review_feedback=StudioReviewFeedback(
            brain_factory=lambda: CoverLabSecondBrain(state_path=tmp_path / "brain.json"),
            editorial_memory_path=memory_path,
        ),
    )
    draft, = service.generate_drafts()
    manifest_path = tmp_path / "studio" / "packages" / draft["id"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["cover_design"] = dict(COVER)  # as rendered by Cover Lab
    manifest_path.write_text(json.dumps(manifest))
    return service, brain, memory_path, draft["id"]


def _reload(tmp_path: Path) -> CoverLabSecondBrain:
    return CoverLabSecondBrain(state_path=tmp_path / "brain.json")


def test_package_approval_is_not_a_cover_like_and_writes_memory_once(tmp_path: Path) -> None:
    service, _, memory_path, pkg = _setup(tmp_path)
    approved = service.approve_package(pkg)
    assert approved["review_decision"]["decision"] == "approved"
    assert approved["review_decision"]["origin"] == "user"
    brain = _reload(tmp_path)
    assert [f for f in brain.state["feedback"] if f.get("cover_id") == "cov-1"] == []
    assert "comp_a" not in brain.compute_preference_profile().composition_weights
    service.approve_package(pkg)  # re-approval must not duplicate the memory entry
    entries = EditorialMemory(path=memory_path).entries
    assert len(entries) == 1 and entries[0]["studio_package_id"] == pkg
    assert entries[0]["source"] == "studio_approval"


def test_rejection_reasons_route_only_design_to_second_brain(tmp_path: Path) -> None:
    service, _, memory_path, pkg = _setup(tmp_path)
    service.approve_package(pkg)
    result = service.reject_package(pkg, reasons=["caption", "topic"], note="weak angle", replace=False)
    decision = result["rejected"]["review_decision"]
    assert decision["reasons"] == ["caption", "topic"] and decision["note"] == "weak angle"
    assert decision["effects"]["second_brain"] == "skipped_reason_not_cover_design"
    assert decision["effects"]["editorial_memory"] == "removed_previous_approval"
    assert EditorialMemory(path=memory_path).entries == []
    assert result["replacement"] is None
    assert "comp_a" not in _reload(tmp_path).compute_preference_profile().composition_weights


def test_cover_design_rejection_records_user_dislike(tmp_path: Path) -> None:
    service, _, _, pkg = _setup(tmp_path)
    service.reject_package(pkg, reasons=["cover_design"], note="too dark", replace=False)
    brain = _reload(tmp_path)
    fb = [f for f in brain.state["feedback"] if f.get("cover_id") == "cov-1"]
    assert fb and fb[-1]["origin"] == "user" and fb[-1]["vote"] == "dislike"
    assert brain.compute_preference_profile().composition_weights["comp_a"] < 0


def test_invalid_rejection_reason_is_refused(tmp_path: Path) -> None:
    service, _, _, pkg = _setup(tmp_path)
    with pytest.raises(StudioError) as err:
        service.reject_package(pkg, reasons=["vibes"], replace=False)
    assert err.value.status == 400


def test_cover_vote_and_retraction_round_trip(tmp_path: Path) -> None:
    service, _, _, pkg = _setup(tmp_path)
    liked = service.record_cover_feedback(pkg, {"vote": "like"})
    assert liked["cover_feedback"]["vote"] == "like"
    assert _reload(tmp_path).compute_preference_profile().composition_weights["comp_a"] > 0
    cleared = service.record_cover_feedback(pkg, {"vote": None})
    assert "cover_feedback" not in cleared
    assert "comp_a" not in _reload(tmp_path).compute_preference_profile().composition_weights


def test_edit_copy_updates_headline_and_caption_and_blocks_em_dash(tmp_path: Path) -> None:
    service, _, _, pkg = _setup(tmp_path)
    current = service.get_package(pkg)
    edited = service.regenerate_package(pkg, {
        "mode": "edit_copy", "revision": current["revision"],
        "headline": "Light Learns to Wait", "caption": "A new caption written by the editor.",
    })
    assert edited["copy_bundle"]["cover_headline"] == "Light Learns to Wait"
    assert edited["caption"] == "A new caption written by the editor."
    assert edited["user_edits"][-1]["fields"] == ["headline", "caption"]
    with pytest.raises(StudioError):
        service.regenerate_package(pkg, {"mode": "edit_copy", "revision": edited["revision"],
                                         "headline": "Light — Waiting"})


# ----------------------------------------------------------------- derived rule retraction
def _two_cover_brain(tmp_path: Path) -> CoverLabSecondBrain:
    brain = CoverLabSecondBrain(state_path=tmp_path / "b.json")
    for cid in ("c1", "c2"):
        brain.record_generated_cover({"cover_id": cid, "composition_id": f"comp_{cid}"})
    return brain


def test_retraction_removes_only_rules_that_feedback_created(tmp_path: Path) -> None:
    brain = _two_cover_brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="dislike", note="too dark", problem_tag="dark_ground")
    brain.record_feedback(cover_id="c2", vote="dislike", note="dark and crowded", problem_tag="dark_ground")
    assert "avoid_excessive_dark_ground" in brain.state["rejected_patterns"]
    assert "avoid_crowded_collage" in brain.state["rejected_patterns"]
    assert "dark_ground" in brain.state["recurring_problems"]
    brain.retract_feedback("c2")
    # c1 still supports the dark rule; the crowded rule and recurring tag came from c2 only.
    assert "avoid_excessive_dark_ground" in brain.state["rejected_patterns"]
    assert "avoid_crowded_collage" not in brain.state["rejected_patterns"]
    assert "dark_ground" not in brain.state["recurring_problems"]
    brain.retract_feedback("c1")
    assert "avoid_excessive_dark_ground" not in brain.state["rejected_patterns"]
    reloaded = CoverLabSecondBrain(state_path=tmp_path / "b.json")
    assert "avoid_excessive_dark_ground" not in reloaded.compute_preference_profile().rejected_patterns


def test_retraction_keeps_rules_that_existed_independently(tmp_path: Path) -> None:
    brain = _two_cover_brain(tmp_path)
    brain.add_rule("avoid_crowded_collage", approved=False)  # explicit, manual rule
    brain.record_feedback(cover_id="c1", vote="dislike", note="crowded")
    brain.retract_feedback("c1")
    assert "avoid_crowded_collage" in brain.state["rejected_patterns"]


def test_changed_vote_drops_rule_from_earlier_dislike(tmp_path: Path) -> None:
    brain = _two_cover_brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="dislike", note="too dark")
    brain.record_feedback(cover_id="c1", vote="like")
    assert "avoid_excessive_dark_ground" not in brain.state["rejected_patterns"]


def test_test_origin_feedback_never_creates_rules(tmp_path: Path) -> None:
    brain = _two_cover_brain(tmp_path)
    brain.record_feedback(cover_id="c1", vote="dislike", note="dark", origin="test")
    assert "avoid_excessive_dark_ground" not in brain.state["rejected_patterns"]
