"""Insights-informed ordering for the spec writer's topic plan and the autopilot's packages.

Owner brief 2026-12-15 (closed loops, job 1). The engagement model
(``src/engagement_learning.py``) already shrinks every feature toward the account baseline;
this module only turns its carousel predictions into an order. It never decides whether a
package passes the gate, never drops a topic and never adds one: every item that goes in comes
out, only its position changes.

Rules:
- Off by default (PREF-011): ``ARTFOLIO_LEARNING_SELECTION=true`` turns it on. Off means the
  callers never build a planner and keep today's order exactly.
- A topic is "proven" only when the model's shrunk prediction is confident enough
  (``MIN_PROVEN_CONFIDENCE``). Unproven topics count as baseline (effect 0), which is the
  shrinkage result itself, so they are neither pushed up nor down.
- A fixed exploration share (``EXPLORATION_SHARE`` = 25%) of slots goes to the first unproven
  topic in the original order, so the system keeps testing what it has not measured instead of
  repeating what it already knows. 25% matches the exploration quota the design weights use
  (``src/insights_feedback.compute_design_weights``); with about four posts a day it is one
  exploration slot a day.
- Without any proven topic the original order is returned unchanged.
- Every decision is recorded: slot, kind, the item's old and new position, the learned score,
  the baseline, the effect, the confidence and the features that carried it.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from src.engagement_learning import EngagementModel, candidate_feature_keys, context_feature_keys

LEARNING_SELECTION_ENV = "ARTFOLIO_LEARNING_SELECTION"
EXPLORATION_SHARE = 0.25
# Below this shrunk confidence a topic's prediction is the baseline with noise on top.
MIN_PROVEN_CONFIDENCE = 0.30
# Score points (0-100 scale) under which a proven difference is not worth a reorder.
MIN_EFFECT_POINTS = 1.0
DEFAULT_LOG_PATH = Path(__file__).resolve().parents[1] / "data" / "autopilot" / "state" / "learning_selection.jsonl"

T = TypeVar("T")


def learning_selection_enabled(environ: Mapping[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(LEARNING_SELECTION_ENV, "")
    return value.strip().lower() == "true"


@dataclass(frozen=True)
class TopicSignal:
    item_id: str
    learned_score: float
    baseline: float
    confidence: float
    proven: bool
    effect: float
    features: tuple[dict[str, Any], ...] = ()


def topic_feature_keys(topic: Mapping[str, Any] | None, works: Sequence[Mapping[str, Any]] = ()) -> tuple[str, ...]:
    """Features the model learned from published carousels that a planned topic can carry:
    the topic id as theme, the topic's artist, and each known work's artist, museum, region,
    period and other candidate features."""
    topic = topic or {}
    keys: list[str] = []
    topic_id = str(topic.get("topic_id") or "").strip()
    if topic_id:
        keys.extend(context_feature_keys({"carousel_theme": topic_id}))
    artist = (topic.get("selection_criteria") or {}).get("artist") if isinstance(
        topic.get("selection_criteria"), Mapping) else None
    if artist:
        keys.extend(candidate_feature_keys({"artist": artist}))
    for work in works:
        keys.extend(candidate_feature_keys(work))
    return tuple(dict.fromkeys(keys))


def score_topic(model: EngagementModel, item_id: str, keys: Sequence[str]) -> TopicSignal:
    carousel = model.for_format("carousel")
    prediction = carousel.score_features(keys)
    raw = prediction.score - carousel.global_score
    proven = carousel.confidence > 0 and prediction.confidence >= MIN_PROVEN_CONFIDENCE
    effect = round(raw, 4) if proven and abs(raw) >= MIN_EFFECT_POINTS else 0.0
    return TopicSignal(
        item_id=item_id,
        learned_score=round(prediction.score, 4),
        baseline=round(carousel.global_score, 4),
        confidence=round(prediction.confidence, 4),
        proven=proven,
        effect=effect,
        features=tuple({"key": c.key, "score": c.score, "confidence": c.confidence, "observations": c.observations}
                       for c in prediction.contributions[:3]),
    )


def is_exploration_slot(slot: int, share: float = EXPLORATION_SHARE) -> bool:
    """Exactly ``share`` of slots over any run of slots, evenly spread (slot 3, 7, 11 at 25%)."""
    return math.floor((slot + 1) * share) > math.floor(slot * share)


@dataclass
class LearningPlanner:
    """Reorders items by learned effect, with a fixed exploration share. Stateful only in its
    slot counter and its decision log. Callers start ``slot`` from the log
    (``active_slots``) so the share holds across runs, not only inside one long batch."""

    model: EngagementModel
    features_of: Callable[[Any], tuple[str, ...]]
    id_of: Callable[[Any], str]
    exploration_share: float = EXPLORATION_SHARE
    slot: int = 0
    context: str = ""
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def signal(self, item: Any) -> TopicSignal:
        return score_topic(self.model, self.id_of(item), self.features_of(item))

    def order(self, items: Sequence[T], *, label: str = "") -> list[T]:
        """The full planned order; one slot and one decision per item."""
        remaining = list(items)
        out: list[T] = []
        base_index = {id(item): index for index, item in enumerate(items)}
        signals = {id(item): self.signal(item) for item in items}
        if not any(signals[id(item)].proven for item in items):
            # Nothing to exploit: no slot is used, so the exploration share counts only the
            # slots where learning could act.
            for index, item in enumerate(items):
                self._record(label, "baseline", item, signals[id(item)], index, index, "no_proven_signal")
            return list(items)
        while remaining:
            item, kind = self._choose(remaining, signals, base_index)
            remaining.remove(item)
            self._record(label, kind, item, signals[id(item)], base_index[id(item)], len(out), "")
            out.append(item)
            self.slot += 1
        return out

    def pick_first(self, items: Sequence[T], *, label: str = "lane") -> list[T]:
        """One slot: the chosen item first, the rest in their original order."""
        if not items:
            return []
        signals = {id(item): self.signal(item) for item in items}
        base_index = {id(item): index for index, item in enumerate(items)}
        if not any(signals[id(item)].proven for item in items):
            self._record(label, "baseline", items[0], signals[id(items[0])], 0, 0, "no_proven_signal")
            return list(items)
        chosen, kind = self._choose(list(items), signals, base_index)
        self._record(label, kind, chosen, signals[id(chosen)], base_index[id(chosen)], 0, "")
        self.slot += 1
        return [chosen, *[item for item in items if item is not chosen]]

    def _choose(self, remaining: list[T], signals: Mapping[int, TopicSignal],
                base_index: Mapping[int, int]) -> tuple[T, str]:
        if is_exploration_slot(self.slot, self.exploration_share):
            unproven = [item for item in remaining if not signals[id(item)].proven]
            if unproven:
                return min(unproven, key=lambda item: base_index[id(item)]), "explore"
        # Exploit: highest effect first; unproven items sit at the baseline (effect 0) and
        # ties keep the original order, so a zero-effect plan changes nothing.
        best = min(remaining, key=lambda item: (-signals[id(item)].effect, base_index[id(item)]))
        return best, "exploit"

    def _record(self, label: str, kind: str, item: Any, signal: TopicSignal, base: int, new: int,
                reason: str) -> None:
        self.decisions.append({
            "context": self.context, "label": label, "slot": self.slot, "kind": kind,
            "item_id": signal.item_id, "base_position": base, "new_position": new,
            "moved": base - new, "learned_score": signal.learned_score, "baseline": signal.baseline,
            "effect": signal.effect, "confidence": signal.confidence, "proven": signal.proven,
            "features": list(signal.features), **({"reason": reason} if reason else {}),
        })

    def summary(self) -> dict[str, Any]:
        return summarize_decisions(self.decisions, model=self.model)


def summarize_decisions(decisions: Sequence[Mapping[str, Any]], *, model: EngagementModel | None = None) -> dict[str, Any]:
    kinds: dict[str, int] = {}
    for decision in decisions:
        kinds[str(decision.get("kind"))] = kinds.get(str(decision.get("kind")), 0) + 1
    moved = [d for d in decisions if d.get("moved")]
    summary: dict[str, Any] = {
        "decisions": len(decisions),
        "kinds": kinds,
        "moved": len(moved),
        "largest_moves": sorted(
            ({"item_id": d["item_id"], "from": d["base_position"], "to": d["new_position"], "kind": d["kind"],
              "effect": d["effect"], "confidence": d["confidence"], "features": list(d.get("features") or [])[:1]}
             for d in moved),
            key=lambda m: -abs(m["from"] - m["to"]))[:5],
    }
    if model is not None:
        carousel = model.for_format("carousel")
        summary["model"] = {"carousel_confidence": carousel.confidence,
                            "carousel_publications": carousel.useful_publications,
                            "baseline": carousel.global_score}
    return summary


def active_slots(rows: Sequence[Mapping[str, Any]], source: str) -> int:
    """Slots already used by ``source`` (explore and exploit decisions): the next run's start."""
    return sum(1 for row in rows if row.get("source") == source and row.get("kind") in {"explore", "exploit"})


def append_log(decisions: Sequence[Mapping[str, Any]], *, now: datetime, path: Path = DEFAULT_LOG_PATH,
               source: str) -> None:
    """One JSON line per decision; the weekly report reads this file."""
    if not decisions:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as handle:
        for decision in decisions:
            handle.write(json.dumps({"at": stamp, "source": source, **decision}, sort_keys=True, default=str) + "\n")


def load_log(path: Path = DEFAULT_LOG_PATH) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def model_from_archive(history: Mapping[str, Any], snapshots: Sequence[Mapping[str, Any]], *,
                       now: datetime) -> EngagementModel:
    """The model as it would have been at ``now``: later publications and snapshots dropped."""
    from src.engagement_learning import build_engagement_model
    from src.insights_storage import parse_aware_timestamp

    visible = [s for s in snapshots if isinstance(s, Mapping)
               and ((captured := parse_aware_timestamp(s.get("captured_at"))) is None or captured <= now)]
    return build_engagement_model(history, visible, now=now)


def load_archive_model(now: datetime) -> tuple[EngagementModel | None, str]:
    """The live model from R2 (history + Insights snapshots), or None with the reason.

    A read failure never stops production: the caller keeps today's order.
    """
    try:
        from src import history_tracker
        from src.insights_storage import InsightsStorage

        history, _ = history_tracker.load_history_with_etag()
        snapshots = InsightsStorage().load_all_snapshots()
        return model_from_archive(history, snapshots, now=now), "loaded"
    except Exception as error:  # noqa: BLE001 - learning is advisory; report and fall back
        return None, f"archive_unavailable:{type(error).__name__}"


def library_works(db_path: Path) -> Callable[[Sequence[str]], list[dict[str, Any]]]:
    """Read-only lookup of library rows (artist, museum, region, period) by canonical id."""
    import sqlite3

    def lookup(ids: Sequence[str]) -> list[dict[str, Any]]:
        wanted = [str(i) for i in ids if i]
        if not wanted or not Path(db_path).is_file():
            return []
        connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            connection.row_factory = sqlite3.Row
            marks = ",".join("?" for _ in wanted)
            rows = connection.execute(
                f"SELECT canonical_id, artist_name, museum_name, region, style_or_period "  # noqa: S608
                f"FROM normalized_artworks WHERE canonical_id IN ({marks})", wanted).fetchall()
        finally:
            connection.close()
        return [dict(row) for row in rows]

    return lookup


def spec_planner(model: EngagementModel, *, topics_by_id: Mapping[str, Mapping[str, Any]],
                 works: Callable[[Sequence[str]], list[dict[str, Any]]] | None = None,
                 context: str) -> LearningPlanner:
    """Planner for curated specs (topic + pinned works) and plain topics alike."""

    def features(item: Mapping[str, Any]) -> tuple[str, ...]:
        topic = topics_by_id.get(str(item.get("topic_id"))) or item
        pinned = item.get("pinned_ids") or ()
        return topic_feature_keys(topic, works(pinned) if works and pinned else ())

    def ident(item: Mapping[str, Any]) -> str:
        return str(item.get("key") or item.get("topic_id"))

    return LearningPlanner(model=model, features_of=features, id_of=ident, context=context)


def signal_dict(signal: TopicSignal) -> dict[str, Any]:
    return asdict(signal)
