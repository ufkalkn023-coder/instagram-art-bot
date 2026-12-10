"""Studio re-renders keep one Second Brain entry per artwork and never self-compare."""

from __future__ import annotations

from pathlib import Path

from src.cover_lab.second_brain import CoverLabSecondBrain


def test_studio_rerender_replaces_its_own_history_entry_only(tmp_path: Path) -> None:
    brain = CoverLabSecondBrain(state_path=tmp_path / "sb.json")
    brain.record_generated_cover({"cover_id": "lab-1", "artwork_id": "art-1", "family_id": "color_block"})
    brain.record_generated_cover(
        {"cover_id": "st-1", "artwork_id": "art-1", "family_id": "quiet_editorial", "source": "carousel_studio"},
        replace_artwork_id="art-1",
    )
    brain.record_generated_cover(
        {"cover_id": "st-2", "artwork_id": "art-1", "family_id": "archival_spine", "source": "carousel_studio"},
        replace_artwork_id="art-1",
    )
    ids = [c["cover_id"] for c in brain.recent_covers(10)]
    assert ids == ["lab-1", "st-2"]  # lab history kept, studio entry replaced not stacked
