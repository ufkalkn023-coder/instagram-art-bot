"""Style is the Opus review's call for reviewed curated copy (owner decision 2026-12-15)."""
from src.autonomous_gate import GateContext, copy_review_promoted, evaluate_autonomous_gate
from src.carousel_copy import find_em_dash_or_slop_violations, style_judged_by_review


def _manifest(caption, headline="Painter and the open window", reviewed=False):
    art = {"canonical_id": "nga_1", "artist": "Ada Painter", "title": "Study", "date": "1650",
           "museum": "National Gallery of Art", "rights_state": "verified_open_usable",
           "is_public_domain": True, "license": "CC0-1.0"}
    record = {"origin": "claude_spec_writer", **({"review": {"verdict": "promote"}} if reviewed else {})}
    return {"cover_artwork": art, "artworks": [], "caption": caption, "cover_design": {"headline": headline},
            "topic": {"title_en": "Ada Painter", "selection_criteria": {"artist": "Ada Painter"}},
            "autopilot_curated_copy": record}


def _codes(manifest, **kwargs):
    result = evaluate_autonomous_gate(manifest, GateContext(), **kwargs)
    return result.failures, result.advisories


CLICHE = "A timeless masterpiece by Ada Painter, painted 1650-1655.\n\nAda Painter, Study, 1650. National Gallery of Art"


def test_style_codes_block_unreviewed_copy():
    failures, _ = _codes(_manifest(CLICHE))
    assert any(f.startswith("banned_cliche") for f in failures)
    assert "numeric_date_range_in_prose" in failures


def test_reviewed_copy_turns_style_codes_into_notes_and_keeps_hard_rules():
    reviewed = _manifest(CLICHE + "\n\nA dash — here", reviewed=True)
    assert copy_review_promoted(reviewed)
    failures, advisories = _codes(reviewed)
    assert not any(f.startswith(("banned_cliche", "numeric_date_range")) for f in failures)
    assert "review_judged:numeric_date_range_in_prose" in advisories
    assert "em_dash:caption" in failures  # owner rule stays hard


def test_review_switch_leaves_the_phrase_list_to_the_reviewer():
    assert "ai_slop:masterpiece" in find_em_dash_or_slop_violations("a masterpiece")
    with style_judged_by_review(True):
        assert find_em_dash_or_slop_violations("a masterpiece — yes") == ["em_dash_forbidden"]
    assert "ai_slop:masterpiece" in find_em_dash_or_slop_violations("a masterpiece")
