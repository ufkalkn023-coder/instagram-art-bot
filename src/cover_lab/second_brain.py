"""Closed-loop Second Brain integration for Artfolio Cover Lab.

Unifies read-only recall from Artfolio's existing memory layers:
1. `.agents/skills/artfolio-continuous-learning/knowledge/preferences.json`
2. `data/editorial_memory.json` (existing published carousel memory)
3. `data/studio/packages/*/manifest.json` (existing Studio review notes via `suggest_editorial_preferences`)

With Cover Lab's own durable feedback & creative decision memory (`data/cover_lab/second_brain_state.json`),
storing likes, dislikes, favorites, star ratings, design notes, approved/rejected rules,
recurring issues, and full generation metadata—and translating them into live numeric preference
weights consumed directly by the Creative Director on subsequent runs.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.cover_lab.paths import CoverLabPaths, resolve_cover_lab_paths
from src.editorial_memory import EditorialMemory

try:
    from src.editorial_preference_suggestions import suggest_editorial_preferences
except ImportError:  # pragma: no cover - optional module present on newer Studio branches
    suggest_editorial_preferences = None  # type: ignore[assignment]


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


@dataclass
class PreferenceProfile:
    """Actionable weights and guardrails consumed directly by the Creative Director."""

    family_weights: dict[str, float] = field(default_factory=dict)
    composition_weights: dict[str, float] = field(default_factory=dict)
    palette_weights: dict[str, float] = field(default_factory=dict)
    typography_weights: dict[str, float] = field(default_factory=dict)
    approved_rules: list[str] = field(default_factory=list)
    rejected_patterns: list[str] = field(default_factory=list)
    recurring_issues: list[str] = field(default_factory=list)
    continuous_learning_rules: list[dict[str, str]] = field(default_factory=list)
    studio_cover_suggestions: list[dict[str, Any]] = field(default_factory=list)
    recent_editorial_artworks: set[str] = field(default_factory=set)
    liked_count: int = 0
    disliked_count: int = 0
    favorite_count: int = 0

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "family_weights": dict(sorted(self.family_weights.items(), key=lambda x: -x[1])),
            "composition_weights": dict(sorted(self.composition_weights.items(), key=lambda x: -x[1])[:12]),
            "palette_weights": dict(sorted(self.palette_weights.items(), key=lambda x: -x[1])[:12]),
            "typography_weights": dict(sorted(self.typography_weights.items(), key=lambda x: -x[1])[:10]),
            "approved_rules": list(self.approved_rules),
            "rejected_patterns": list(self.rejected_patterns),
            "recurring_issues": list(self.recurring_issues),
            "continuous_learning_rules_count": len(self.continuous_learning_rules),
            "studio_cover_suggestions_count": len(self.studio_cover_suggestions),
            "liked_count": self.liked_count,
            "disliked_count": self.disliked_count,
            "favorite_count": self.favorite_count,
        }


# Who produced a feedback event. Only "user" (and legacy events without an origin, which
# were all written by the owner through the Cover Lab UI) shape preference weights.
# Automatic QA results, test fixtures and system guesses are stored apart and never count.
FEEDBACK_ORIGINS = ("user", "auto_qa", "test", "system_inference")
PREFERENCE_ORIGINS = frozenset({"user"})


# Negative-note keywords (English and Turkish) that turn a dislike into a rejected pattern.
_NOTE_RULE_CUES: dict[str, tuple[str, ...]] = {
    "avoid_excessive_dark_ground": ("dark", "karanlik", "karanlık"),
    "avoid_crowded_collage": ("crowded", "kalabalik", "kalabalık"),
}


def _feedback_origin(item: dict[str, Any]) -> str:
    return str(item.get("origin") or "user")


DEFAULT_APPROVED_RULES: list[str] = [
    "Keep viewer-facing copy in natural English with zero em-dashes.",
    "Honor prototype_b_layered_type.png intersecting z-depth and clean knockout discipline.",
    "Avoid repetitive dark bottom gradients over full-bleed paintings.",
    "Never reuse the cover artwork inside inner carousel slides.",
]

DEFAULT_REJECTED_PATTERNS: list[str] = [
    "canva_template_gradient_overlay",
    "generic_centered_white_text_on_dark_scrim",
    "em_dash_punctuation",
    "same_artist_locked_to_single_family",
]


class CoverLabSecondBrain:
    """Persistent Cover Lab preference & decision engine linked to Artfolio's existing Second Brain."""

    def __init__(
        self,
        paths: CoverLabPaths | None = None,
        state_path: Path | None = None,
    ):
        self.paths = paths or resolve_cover_lab_paths()
        self.state_path = state_path or (self.paths.lab_data_dir / "second_brain_state.json")
        self.state = self._load_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "updated_at": _utc_now(),
            "seed_preferences": {
                "liked_prototypes": ["prototype_b_layered_type.png"],
                "initial_family_boost": {"layered_typography": 0.12},
            },
            "approved_rules": list(DEFAULT_APPROVED_RULES),
            "rejected_patterns": list(DEFAULT_REJECTED_PATTERNS),
            "covers": [],          # full generation metadata & creative briefs
            "feedback": [],        # like / dislike / rating / favorite / notes
            "recurring_problems": [],
        }

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return self._default_state()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                default = self._default_state()
                for key, val in default.items():
                    data.setdefault(key, val)
                return data
        except (OSError, ValueError):
            pass
        return self._default_state()

    def save(self) -> None:
        self.state["updated_at"] = _utc_now()
        _atomic_write_json(self.state_path, self.state)

    def read_continuous_learning_preferences(self) -> list[dict[str, str]]:
        pref_path = self.paths.cl_knowledge_dir / "preferences.json"
        if not pref_path.is_file():
            return []
        try:
            raw = json.loads(pref_path.read_text(encoding="utf-8"))
            out: list[dict[str, str]] = []
            for p in raw.get("preferences", []):
                if isinstance(p, dict) and p.get("status") == "ACTIVE":
                    out.append(
                        {
                            "id": str(p.get("id", "")),
                            "scope": str(p.get("scope", "")),
                            "rule": str(p.get("rule", "")),
                        }
                    )
            return out
        except (OSError, ValueError):
            return []

    def read_editorial_memory_artworks(self) -> set[str]:
        if not self.paths.editorial_memory_path.is_file():
            return set()
        try:
            mem = EditorialMemory(path=self.paths.editorial_memory_path)
            ids: set[str] = set()
            for entry in mem.entries:
                for aid in entry.get("artwork_ids") or ():
                    if aid:
                        ids.add(str(aid).strip())
            return ids
        except Exception:
            return set()

    def read_studio_cover_suggestions(self) -> list[dict[str, Any]]:
        if not self.paths.studio_packages_dir.is_dir():
            return []
        if suggest_editorial_preferences is not None:
            try:
                report = suggest_editorial_preferences(
                    packages_dir=self.paths.studio_packages_dir,
                    min_examples=2,
                )
                items = report.get("suggestions", []) if isinstance(report, dict) else []
                return [s for s in items if isinstance(s, dict) and s.get("scope") == "cover"]
            except Exception:
                return []
        # Fallback read-only scan of Studio manifests when optional suggestion helper is absent
        notes: list[dict[str, Any]] = []
        for manifest in sorted(self.paths.studio_packages_dir.glob("*/manifest.json"))[:60]:
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                review = data.get("review") or data.get("review_notes") or {}
                if isinstance(review, dict) and review.get("cover"):
                    notes.append({"scope": "cover", "package_id": manifest.parent.name, "note": str(review["cover"])[:160]})
            except (OSError, ValueError):
                continue
        return notes

    def record_generated_cover(
        self,
        metadata: dict[str, Any],
        *,
        autosave: bool = True,
        replace_artwork_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a generated cover to history.

        ``replace_artwork_id`` lets a producer that re-renders one living cover (the Carousel
        Studio re-draws a package cover after headline or design edits) keep a single history
        entry per artwork for that producer, instead of stacking duplicates that would skew
        family balance and visual-novelty checks.
        """
        cover_id = str(metadata.get("cover_id") or "")
        source = str(metadata.get("source") or "cover_lab")
        entry = {
            "cover_id": cover_id,
            "created_at": metadata.get("created_at") or _utc_now(),
            "topic_title": metadata.get("topic_title", ""),
            "headline": metadata.get("headline", ""),
            "family_id": metadata.get("family_id", ""),
            "composition_id": metadata.get("composition_id", ""),
            "palette_id": metadata.get("palette_id", ""),
            "typography_id": metadata.get("typography_id", ""),
            "texture_id": metadata.get("texture_id", ""),
            "crop_mode": metadata.get("crop_mode", ""),
            "headline_pattern": metadata.get("headline_pattern", ""),
            "artwork_id": metadata.get("artwork_id", ""),
            "artist": metadata.get("artist", ""),
            "dhash": metadata.get("dhash", ""),
            "render_ms": metadata.get("render_ms", 0),
            "qa_passed": bool(metadata.get("qa_passed", False)),
            "output_png": metadata.get("output_png", ""),
            "brief": metadata.get("brief", {}),
            "source": source,
        }
        # Replace if regenerating same cover_id, else append
        existing = [
            c
            for c in self.state["covers"]
            if c.get("cover_id") != cover_id
            and not (
                replace_artwork_id
                and c.get("artwork_id") == replace_artwork_id
                and str(c.get("source") or "cover_lab") == source
            )
        ]
        existing.append(entry)
        self.state["covers"] = existing[-500:]
        if autosave:
            self.save()
        return entry

    def record_feedback(
        self,
        *,
        cover_id: str,
        vote: str | None = None,  # "like" | "dislike" | None
        rating: int | None = None,  # 1..5
        favorite: bool | None = None,
        note: str = "",
        problem_tag: str = "",
        cover_meta: dict[str, Any] | None = None,
        autosave: bool = True,
        origin: str = "user",
    ) -> dict[str, Any]:
        if origin not in FEEDBACK_ORIGINS:
            raise ValueError(f"Unsupported feedback origin: {origin}")
        stored_meta = next((c for c in self.state["covers"] if c.get("cover_id") == cover_id), {})
        merged_meta = {**dict(cover_meta or {}), **stored_meta}
        if vote is not None and vote not in ("like", "dislike", "neutral"):
            raise ValueError(f"Unsupported vote: {vote}")
        if rating is not None and not (1 <= int(rating) <= 5):
            raise ValueError("Rating must be between 1 and 5.")

        fb = {
            "cover_id": cover_id,
            "timestamp": _utc_now(),
            "vote": vote,
            "rating": int(rating) if rating is not None else None,
            "favorite": favorite,
            "note": str(note or "").strip()[:500],
            "problem_tag": str(problem_tag or "").strip()[:80],
            "family_id": merged_meta.get("family_id", ""),
            "composition_id": merged_meta.get("composition_id", ""),
            "palette_id": merged_meta.get("palette_id", ""),
            "typography_id": merged_meta.get("typography_id", ""),
            "crop_mode": merged_meta.get("crop_mode", ""),
            "origin": origin,
        }
        self.state["feedback"].append(fb)
        if origin not in PREFERENCE_ORIGINS:
            # Non-user signals are kept for audit only: no recurring problems, no rules.
            if autosave:
                self.save()
            return fb

        # Rules derived from feedback carry provenance (which covers support them), so a
        # retraction or a changed vote removes exactly the rules that feedback created.
        self._sync_derived_rules()

        if autosave:
            self.save()
        return fb

    def retract_feedback(self, cover_id: str, *, origin: str = "user", autosave: bool = True) -> dict[str, Any]:
        """Undo earlier feedback for a cover (append-only: history is kept, weights reset).

        Feedback recorded after the retraction counts again, so a user can change their mind.
        """
        event = {"cover_id": cover_id, "timestamp": _utc_now(), "retracted": True, "origin": origin}
        self.state["feedback"].append(event)
        self._sync_derived_rules()
        if autosave:
            self.save()
        return event

    def _latest_feedback_by_cover(self, origins: frozenset[str] | None = PREFERENCE_ORIGINS) -> dict[str, dict[str, Any]]:
        """Latest merged state per cover; repeats overwrite instead of stacking, retractions reset."""
        latest: dict[str, dict[str, Any]] = {}
        for item in self.state.get("feedback", []):
            cid = item.get("cover_id")
            if not cid or (origins is not None and _feedback_origin(item) not in origins):
                continue
            if item.get("retracted"):
                latest.pop(cid, None)
                continue
            prev = latest.get(cid, dict(item))
            for k in ("vote", "rating", "favorite", "note", "problem_tag"):
                if item.get(k) is not None and item.get(k) != "":
                    prev[k] = item[k]
            for k in ("family_id", "composition_id", "palette_id", "typography_id"):
                if item.get(k):
                    prev[k] = item[k]
            latest[cid] = prev
        return latest

    def add_rule(self, rule: str, *, approved: bool = True) -> None:
        key = "approved_rules" if approved else "rejected_patterns"
        cleaned = str(rule or "").strip()
        if not cleaned:
            return
        pinned = self.state.setdefault("pinned_rules", {}).setdefault(key, [])
        if cleaned not in pinned:
            pinned.append(cleaned)  # explicit rules are never removed by a feedback retraction
        if cleaned not in self.state[key]:
            self.state[key].append(cleaned)
        self.save()

    def _derive_rule_sources(self) -> dict[str, dict[str, set[str]]]:
        """Rules supported by the current (latest, non-retracted) user feedback, with their covers."""
        patterns: dict[str, set[str]] = {}
        tags: dict[str, set[str]] = {}
        for cid, entry in self._latest_feedback_by_cover().items():
            tag = str(entry.get("problem_tag") or "").strip()
            if tag:
                tags.setdefault(tag, set()).add(cid)
            rating = entry.get("rating")
            negative = entry.get("vote") == "dislike" or (rating is not None and int(rating) <= 2)
            if not negative:
                continue
            note = str(entry.get("note") or "").lower()
            for rule, cues in _NOTE_RULE_CUES.items():
                if any(cue in note for cue in cues):
                    patterns.setdefault(rule, set()).add(cid)
        return {
            "rejected_patterns": patterns,
            # A problem is recurring once it was reported on two different covers.
            "recurring_problems": {t: c for t, c in tags.items() if len(c) >= 2},
        }

    def _sync_derived_rules(self) -> None:
        derived = self._derive_rule_sources()
        previous = self.state.get("derived_rules") or {}
        pinned_all = self.state.setdefault("pinned_rules", {})
        for key, protected in (
            ("rejected_patterns", set(DEFAULT_REJECTED_PATTERNS)),
            ("recurring_problems", set()),
        ):
            current: list[str] = self.state.setdefault(key, [])
            pinned: list[str] = pinned_all.setdefault(key, [])
            prev_rules = set((previous.get(key) or {}).keys())
            new_rules = derived[key]
            for rule in new_rules:
                if rule not in current:
                    current.append(rule)
                elif rule not in prev_rules and rule not in pinned:
                    # Present before any feedback derived it (default, manual or legacy
                    # state without provenance): keep it regardless of this feedback.
                    pinned.append(rule)
            for rule in prev_rules - set(new_rules):
                if rule in current and rule not in pinned and rule not in protected:
                    current.remove(rule)
        self.state["derived_rules"] = {
            key: {rule: sorted(cids) for rule, cids in rules.items()} for key, rules in derived.items()
        }

    def get_feedback_for_cover(self, cover_id: str) -> dict[str, Any]:
        vote = None
        rating = None
        favorite = False
        notes: list[str] = []
        for item in self.state.get("feedback", []):
            if item.get("cover_id") != cover_id or _feedback_origin(item) not in PREFERENCE_ORIGINS:
                continue
            if item.get("retracted"):
                vote, rating, favorite, notes = None, None, False, []
                continue
            if item.get("vote") is not None:
                vote = item["vote"]
            if item.get("rating") is not None:
                rating = item["rating"]
            if item.get("favorite") is not None:
                favorite = bool(item["favorite"])
            if item.get("note"):
                notes.append(item["note"])
        return {
            "vote": vote,
            "rating": rating,
            "favorite": favorite,
            "notes": notes,
        }

    def compute_preference_profile(self) -> PreferenceProfile:
        """Aggregate all Second Brain signals into bounded decision weights in [-0.65, +0.65]."""
        fam: dict[str, float] = {}
        comp: dict[str, float] = {}
        pal: dict[str, float] = {}
        typ: dict[str, float] = {}

        # Honor seed preference (user explicitly liked prototype_b_layered_type.png)
        for fid, boost in (
            self.state.get("seed_preferences", {}).get("initial_family_boost", {}).items()
        ):
            fam[fid] = fam.get(fid, 0.0) + float(boost)

        # Latest user state per cover_id: repeats overwrite, retractions reset, and
        # automatic or test signals never become preferences.
        latest_by_cover = self._latest_feedback_by_cover()

        liked_count = 0
        disliked_count = 0
        favorite_count = 0

        for entry in latest_by_cover.values():
            delta = 0.0
            vote = entry.get("vote")
            rating = entry.get("rating")
            fav = bool(entry.get("favorite"))

            if vote == "like":
                delta += 0.22
                liked_count += 1
            elif vote == "dislike":
                delta -= 0.30
                disliked_count += 1

            if fav:
                delta += 0.18
                favorite_count += 1

            if rating is not None:
                # 5 -> +0.20, 4 -> +0.10, 3 -> 0.0, 2 -> -0.15, 1 -> -0.28
                rating_map = {5: 0.20, 4: 0.10, 3: 0.0, 2: -0.15, 1: -0.28}
                delta += rating_map.get(int(rating), 0.0)

            if delta == 0.0:
                continue

            if entry.get("family_id"):
                k = entry["family_id"]
                fam[k] = round(max(-0.65, min(0.65, fam.get(k, 0.0) + delta)), 3)
            if entry.get("composition_id"):
                k = entry["composition_id"]
                comp[k] = round(max(-0.65, min(0.65, comp.get(k, 0.0) + delta * 1.1)), 3)
            if entry.get("palette_id"):
                k = entry["palette_id"]
                pal[k] = round(max(-0.65, min(0.65, pal.get(k, 0.0) + delta * 0.9)), 3)
            if entry.get("typography_id"):
                k = entry["typography_id"]
                typ[k] = round(max(-0.65, min(0.65, typ.get(k, 0.0) + delta * 0.85)), 3)

        return PreferenceProfile(
            family_weights=fam,
            composition_weights=comp,
            palette_weights=pal,
            typography_weights=typ,
            approved_rules=list(self.state.get("approved_rules", [])),
            rejected_patterns=list(self.state.get("rejected_patterns", [])),
            recurring_issues=list(self.state.get("recurring_problems", [])),
            continuous_learning_rules=self.read_continuous_learning_preferences(),
            studio_cover_suggestions=self.read_studio_cover_suggestions(),
            recent_editorial_artworks=self.read_editorial_memory_artworks(),
            liked_count=liked_count,
            disliked_count=disliked_count,
            favorite_count=favorite_count,
        )

    def recent_covers(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self.state.get("covers", []))[-limit:]

    def export_continuous_learning_proposal(self, out_path: Path | None = None) -> Path:
        """Export a non-destructive proposal JSON compatible with artfolio-continuous-learning."""
        profile = self.compute_preference_profile()
        target = out_path or (self.paths.lab_data_dir / "cl_preference_proposal.json")
        payload = {
            "source": "artfolio-cover-lab",
            "generated_at": _utc_now(),
            "requires_human_approval": True,
            "summary": profile.to_summary_dict(),
            "sample_count": len(self.state.get("feedback", [])),
        }
        _atomic_write_json(target, payload)
        return target
