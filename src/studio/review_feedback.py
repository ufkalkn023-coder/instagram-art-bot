"""Route explicit Studio review decisions to the existing memory systems, once each.

Ownership (no fact is written to two stores):

* Studio manifest: the package decision itself (approved / rejected, reasons, note).
* Cover Lab Second Brain: only explicit *design* signals, always ``origin="user"``:
  a cover like/dislike button, or a rejection whose reasons include ``cover_design``.
  Approving a package is **not** read as liking its cover.
* ``data/editorial_memory.json``: one entry per approved package (anti-repetition),
  linked back through ``studio_package_id``; removed again if that package is rejected.

Both stores are optional so tests and isolated simulations can run without touching
the real Second Brain or editorial memory.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from src.editorial_memory import EditorialMemory

# Why a package was rejected. Only "cover_design" says anything about the cover design.
REJECTION_REASONS: tuple[str, ...] = (
    "cover_design",
    "artwork_selection",
    "headline",
    "caption",
    "research_accuracy",
    "topic",
    "other",
)
COVER_VOTES: tuple[str, ...] = ("like", "dislike")


def normalize_rejection_reasons(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)) or not all(isinstance(r, str) for r in raw):
        raise ValueError("reasons must be a list of strings")
    unknown = [r for r in raw if r not in REJECTION_REASONS]
    if unknown:
        raise ValueError(f"Unsupported rejection reason(s): {', '.join(unknown)}")
    return list(dict.fromkeys(raw))


def _cover_meta(manifest: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    design = manifest.get("cover_design") if isinstance(manifest.get("cover_design"), Mapping) else {}
    cover_id = str((design or {}).get("cover_id") or "").strip()
    meta = {
        key: (design or {}).get(key)
        for key in ("family_id", "composition_id", "palette_id", "typography_id", "crop_mode")
        if (design or {}).get(key)
    }
    return cover_id, meta


class StudioReviewFeedback:
    def __init__(
        self,
        *,
        brain_factory: Callable[[], Any] | None = None,
        editorial_memory_path: Path | None = None,
    ) -> None:
        self._brain_factory = brain_factory
        self._memory_path = Path(editorial_memory_path) if editorial_memory_path else None

    # ----------------------------------------------------------------- Second Brain
    def _brain(self) -> Any | None:
        return self._brain_factory() if self._brain_factory is not None else None

    def record_cover_vote(
        self, manifest: Mapping[str, Any], vote: str | None, *, note: str = ""
    ) -> dict[str, Any]:
        """Explicit cover like/dislike from Studio; ``vote=None`` retracts the earlier vote."""
        cover_id, meta = _cover_meta(manifest)
        if not cover_id:
            return {"recorded": False, "reason": "package_has_no_cover_lab_cover"}
        brain = self._brain()
        if brain is None:
            return {"recorded": False, "reason": "second_brain_not_configured"}
        if vote is None:
            brain.retract_feedback(cover_id, origin="user")
            return {"recorded": True, "cover_id": cover_id, "vote": None, "retracted": True}
        if vote not in COVER_VOTES:
            raise ValueError(f"Unsupported vote: {vote}")
        brain.record_feedback(
            cover_id=cover_id,
            vote=vote,
            note=note,
            problem_tag="studio_cover_vote" if vote == "dislike" else "",
            cover_meta=meta,
            origin="user",
        )
        return {"recorded": True, "cover_id": cover_id, "vote": vote}

    def record_package_decision(
        self,
        manifest: Mapping[str, Any],
        decision: str,
        *,
        reasons: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Apply side effects of an approve/reject decision; returns an audit summary."""
        reasons = list(reasons or [])
        audit: dict[str, Any] = {"second_brain": "not_written", "editorial_memory": "not_written"}
        package_id = str(manifest.get("id") or "")
        if decision == "approved":
            if self._memory_path is not None:
                memory = EditorialMemory(path=self._memory_path)
                topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
                works = [manifest.get("cover_artwork"), *(manifest.get("artworks") or [])]
                works = [w for w in works if isinstance(w, Mapping)]
                memory.upsert_studio_approval(
                    package_id=package_id,
                    topic_id=str((topic or {}).get("topic_id") or package_id),
                    title_en=str((manifest.get("copy_bundle") or {}).get("cover_headline")
                                 or manifest.get("theme_title") or ""),
                    artwork_ids=[str(w.get("canonical_id") or w.get("id") or "") for w in works],
                    artists=[str(w.get("artist") or "") for w in works],
                    category=str((topic or {}).get("category") or ""),
                    cover_family=str(manifest.get("cover_template") or ""),
                    palette=str(manifest.get("palette") or ""),
                    approved_at=str(manifest.get("approved_at") or ""),
                )
                audit["editorial_memory"] = "upserted"
            return audit
        if decision != "rejected":
            raise ValueError(f"Unsupported decision: {decision}")
        if self._memory_path is not None and self._memory_path.is_file():
            if EditorialMemory(path=self._memory_path).remove_studio_package(package_id):
                audit["editorial_memory"] = "removed_previous_approval"
        if "cover_design" in reasons:
            result = self.record_cover_vote(manifest, "dislike", note=note)
            audit["second_brain"] = "cover_dislike" if result.get("recorded") else result.get("reason")
        else:
            audit["second_brain"] = "skipped_reason_not_cover_design"
        return audit
