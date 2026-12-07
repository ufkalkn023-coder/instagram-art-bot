"""Autonomous carousel production: one scheduled slot -> one Studio review package.

This module does not generate carousels itself. It orchestrates the existing pipeline,
``CarouselStudioService.generate_drafts(topic_id=...)`` from ``scripts/studio.py``:
research context -> artwork candidates -> curatorial selection -> headline -> Cover Lab
cover -> inner slides -> EN caption + TR control text -> technical QA (preflight) ->
editorial QA. What it adds around that pipeline:

* topic choice from the existing 1,000-topic pool (availability, research depth,
  diversity, recent history, explicit user decisions, bounded exploration);
* a per-slot ledger so a re-run of the same slot never creates a duplicate package and an
  interrupted run resumes instead of starting over;
* bounded fallback to another topic (``max_topic_attempts``), never an endless retry;
* a ``production`` record on every package: stages, timings, fallbacks, model status and
  readiness. Every package stays a Studio draft that needs explicit user approval; this
  module never approves, queues or publishes anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.curatorial_relevance import _fts_term_query, build_topic_profile, count_primary_archive_hits
from src.editorial_memory import EditorialMemory
from src.model_usage import ModelBudget, ModelCallGuard, use_guard
from src.production_metrics import collect_stages

DEFAULT_SLOTS_PER_DAY = 4
MAX_SLOTS_PER_DAY = 6
DEFAULT_MAX_TOPIC_ATTEMPTS = 3
TOPIC_REUSE_DAYS = 60
TOPIC_FAILURE_COOLDOWN_DAYS = 14
ARTIST_COOLDOWN_DAYS = 7
CATEGORY_WINDOW = 6
PRERANK_LIMIT = 40
REQUIRED_TOTAL_WORKS = 6  # cover + 5 inner slides (Studio default)

READY_FOR_REVIEW = "ready_for_review"
EDITORIAL_STATUSES = (
    READY_FOR_REVIEW,
    "awaiting_model",
    "needs_research",
    "editorial_blocked",
    "technical_failed",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _parse_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# --------------------------------------------------------------------------- history
@dataclass
class ProductionHistory:
    """Everything topic choice needs to know about what was already made or decided."""

    topic_last_used: dict[str, datetime] = field(default_factory=dict)
    topic_failures: dict[str, tuple[datetime, str]] = field(default_factory=dict)
    recent_categories: list[str] = field(default_factory=list)  # newest last
    artist_last_used: dict[str, datetime] = field(default_factory=dict)
    category_feedback: dict[str, float] = field(default_factory=dict)
    memory: EditorialMemory | None = None

    def note_topic(self, topic_id: str, when: datetime) -> None:
        prev = self.topic_last_used.get(topic_id)
        if prev is None or when > prev:
            self.topic_last_used[topic_id] = when


def load_production_history(
    *,
    runs_dir: Path,
    studio_packages_dir: Path,
    editorial_memory_path: Path | None,
) -> ProductionHistory:
    history = ProductionHistory()
    produced: list[tuple[datetime, str]] = []
    if runs_dir.is_dir():
        for path in sorted(runs_dir.glob("*.json")):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for attempt in rec.get("attempts") or ():
                when = _parse_dt(attempt.get("finished_at")) or _parse_dt(rec.get("started_at"))
                tid = str(attempt.get("topic_id") or "")
                if not tid or when is None:
                    continue
                if attempt.get("outcome") == "package_created":
                    history.note_topic(tid, when)
                else:
                    history.topic_failures[tid] = (when, str(attempt.get("failure_reason") or "failed"))
    if studio_packages_dir.is_dir():
        for manifest_path in studio_packages_dir.glob("*/manifest.json"):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
            when = _parse_dt(manifest.get("created_at"))
            tid = str((topic or {}).get("topic_id") or "")
            if when is None:
                continue
            if tid:
                history.note_topic(tid, when)
            produced.append((when, str((topic or {}).get("category") or "")))
            works = [manifest.get("cover_artwork"), *(manifest.get("artworks") or [])]
            for art in works:
                if isinstance(art, Mapping) and art.get("artist"):
                    name = str(art["artist"]).strip().lower()
                    prev = history.artist_last_used.get(name)
                    if prev is None or when > prev:
                        history.artist_last_used[name] = when
            decision = manifest.get("review_decision") if isinstance(manifest.get("review_decision"), Mapping) else None
            category = str((topic or {}).get("category") or "")
            # Only explicit user decisions shape preferences.
            if decision and decision.get("origin") == "user" and category:
                delta = 0.0
                if decision.get("decision") == "approved":
                    delta = 0.05
                elif decision.get("decision") == "rejected" and "topic" in (decision.get("reasons") or ()):
                    delta = -0.10
                history.category_feedback[category] = history.category_feedback.get(category, 0.0) + delta
    produced.sort()
    history.recent_categories = [c for _, c in produced if c][-CATEGORY_WINDOW:]
    if editorial_memory_path is not None and Path(editorial_memory_path).is_file():
        history.memory = EditorialMemory(path=Path(editorial_memory_path))
        for entry in history.memory.entries:
            when = _parse_dt(entry.get("published_at"))
            if when is not None and entry.get("topic_id"):
                history.note_topic(str(entry["topic_id"]), when)
    return history


# --------------------------------------------------------------------------- topics
def _jitter(seed: str) -> float:
    return int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF


def _research_depth(profile: Any, conn: sqlite3.Connection, *, sample: int = 30) -> float:
    """Share of the topic's likely works that have sourced research facts (0..1)."""
    try:
        if profile.artist:
            surname = profile.artist.split()[-1]
            rows = conn.execute(
                "SELECT canonical_id FROM normalized_artworks WHERE artist_name LIKE ? "
                "AND work_copyright_status = 'public_domain' LIMIT ?",
                [f"%{surname}%", sample],
            ).fetchall()
        else:
            query = _fts_term_query(profile.anchor_terms)
            if not query:
                return 0.0
            rows = conn.execute(
                "SELECT f.canonical_id FROM artworks_fts f JOIN normalized_artworks n "
                "ON n.canonical_id = f.canonical_id WHERE artworks_fts MATCH ? "
                "AND n.work_copyright_status = 'public_domain' LIMIT ?",
                [query, sample],
            ).fetchall()
        ids = [r[0] for r in rows]
        if not ids:
            return 0.0
        marks = ",".join("?" * len(ids))
        with_facts = conn.execute(
            f"SELECT COUNT(DISTINCT canonical_id) FROM artwork_facts WHERE canonical_id IN ({marks})", ids
        ).fetchone()[0]
        return round(with_facts / len(ids), 3)
    except sqlite3.Error:
        return 0.0


@dataclass
class TopicChoice:
    topic: dict[str, Any]
    score: float
    breakdown: dict[str, float]


def rank_topics(
    pool: Sequence[Mapping[str, Any]],
    history: ProductionHistory,
    *,
    now: datetime,
    seed: str,
    library_db: Path | None,
    exclude_topic_ids: Sequence[str] = (),
    limit: int = DEFAULT_MAX_TOPIC_ATTEMPTS,
    required_total: int = REQUIRED_TOTAL_WORKS,
) -> tuple[list[TopicChoice], dict[str, int]]:
    """Rank pool topics for one slot. Returns (choices, exclusion counts for the audit)."""
    excluded = {str(t) for t in exclude_topic_ids}
    skipped: dict[str, int] = {}

    def _skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    prerank: list[tuple[float, dict[str, Any], dict[str, float]]] = []
    for raw in pool:
        topic = dict(raw)
        tid = str(topic.get("topic_id") or "")
        if not tid or tid in excluded:
            _skip("excluded_this_run")
            continue
        last = history.topic_last_used.get(tid)
        if last is not None and now - last < timedelta(days=TOPIC_REUSE_DAYS):
            _skip("used_recently")
            continue
        failure = history.topic_failures.get(tid)
        if failure is not None and now - failure[0] < timedelta(days=TOPIC_FAILURE_COOLDOWN_DAYS):
            _skip("failed_recently")
            continue
        if history.memory is not None and history.memory.check(topic, reference_time=now).blocked:
            _skip("editorial_memory_repetition")
            continue
        category = str(topic.get("category") or "")
        artist = str((topic.get("selection_criteria") or {}).get("artist") or "").strip().lower()
        breakdown = {
            "editorial": round(float(topic.get("editorial_score") or 0) / 100.0, 3),
            "category_repeat": -0.15 * history.recent_categories.count(category),
            "user_preference": max(-0.3, min(0.15, history.category_feedback.get(category, 0.0))),
            "exploration": round(_jitter(f"{seed}:{tid}"), 3),
            "artist_recent": 0.0,
        }
        if artist:
            last_artist = history.artist_last_used.get(artist)
            if last_artist is not None and now - last_artist < timedelta(days=ARTIST_COOLDOWN_DAYS):
                breakdown["artist_recent"] = -0.25
        pre = (
            0.30 * breakdown["editorial"]
            + 0.10 * breakdown["exploration"]
            + breakdown["category_repeat"]
            + breakdown["user_preference"]
            + breakdown["artist_recent"]
        )
        prerank.append((pre, topic, breakdown))
    prerank.sort(key=lambda item: (-item[0], str(item[1].get("topic_id"))))

    choices: list[TopicChoice] = []
    conn = None
    if library_db is not None and Path(library_db).is_file():
        conn = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True, timeout=5.0)
    try:
        for pre, topic, breakdown in prerank[:PRERANK_LIMIT]:
            if conn is not None:
                profile = build_topic_profile(topic)
                cap = required_total * 2
                fillable = count_primary_archive_hits(profile, conn, publish_ready_only=False, limit=cap)
                if fillable < required_total:
                    _skip("insufficient_artworks_estimate")
                    continue
                ready = count_primary_archive_hits(profile, conn, publish_ready_only=True, limit=cap)
                # Saturating: an easy topic stops gaining once it can clearly be filled.
                breakdown["availability"] = round(min(1.0, ready / cap), 3)
                breakdown["research"] = _research_depth(profile, conn)
            else:
                breakdown["availability"] = 0.0
                breakdown["research"] = 0.0
            score = pre + 0.20 * breakdown["availability"] + 0.20 * breakdown["research"]
            choices.append(TopicChoice(topic=topic, score=round(score, 4), breakdown=breakdown))
    finally:
        if conn is not None:
            conn.close()
    choices.sort(key=lambda c: (-c.score, str(c.topic.get("topic_id"))))
    return choices[: max(1, limit)], skipped


# --------------------------------------------------------------------------- readiness
def classify_package(manifest: Mapping[str, Any], *, model_policy: str) -> dict[str, Any]:
    """Separate 'technically produced' from 'editorially ready for review'."""
    audit = manifest.get("selection_audit") if isinstance(manifest.get("selection_audit"), Mapping) else {}
    model = (audit or {}).get("model") or {}
    research = (audit or {}).get("research") or {}
    preflight_ok = bool((manifest.get("preflight") or {}).get("passed"))
    editorial = manifest.get("editorial_quality") if isinstance(manifest.get("editorial_quality"), Mapping) else None
    editorial_ok = bool(editorial.get("passed")) if editorial is not None else False
    research_ok = bool(research.get("sufficient"))
    model_used = bool(model.get("used"))

    fallback_reasons: list[str] = []
    if model_used:
        model_status = "used"
    elif not model.get("requested"):
        model_status = "disabled_by_policy" if model_policy == "disabled" else "not_requested"
        fallback_reasons.append(f"template_caption:{model_status}")
    else:
        reason = str(model.get("fallback_reason") or "model_unavailable")
        model_status = reason.removeprefix("model_")
        fallback_reasons.append(f"template_caption:{reason}")
    if model.get("requested") and model.get("headline_status") not in (None, "grounded"):
        fallback_reasons.append(f"headline:{model.get('headline_status')}")
    design = manifest.get("cover_design") if isinstance(manifest.get("cover_design"), Mapping) else None
    if not design or not design.get("cover_id"):
        fallback_reasons.append("cover:legacy_renderer")
    if (audit or {}).get("source_fallback_reason"):
        fallback_reasons.append(f"source:{audit['source_fallback_reason']}")
    for rep in (audit or {}).get("replacements") or ():
        fallback_reasons.append(f"artwork_replaced:{rep.get('reason') or 'fallback'}")

    if not preflight_ok:
        status = "technical_failed"
    elif not editorial_ok:
        status = "editorial_blocked"
    elif not research_ok:
        status = "needs_research"
    elif not model_used:
        status = "awaiting_model"
    else:
        status = READY_FOR_REVIEW
    return {
        "technical_status": "passed" if preflight_ok else "failed",
        "technical_errors": list((manifest.get("preflight") or {}).get("errors") or [])[:8],
        "editorial_qa_passed": editorial_ok,
        "editorial_blocking_reasons": list((editorial or {}).get("blocking_reasons") or [])[:8],
        "research_sufficient": research_ok,
        "model_status": model_status,
        "copy_origin": (audit or {}).get("copy_origin") or ("existing_gemini" if model_used else "offline_template"),
        "editorial_status": status,
        "fallback_reasons": fallback_reasons,
        # Hard invariants: nothing autonomous is approved, queued or published.
        "review_required": True,
        "review_status": "pending_user_review",
        "publish_status": "not_queued",
    }


# --------------------------------------------------------------------------- runner
@dataclass
class ProductionConfig:
    production_dir: Path
    topic_pool: Sequence[Mapping[str, Any]]
    library_db: Path | None
    studio_packages_dir: Path
    editorial_memory_path: Path | None = None
    slots_per_day: int = DEFAULT_SLOTS_PER_DAY
    max_topic_attempts: int = DEFAULT_MAX_TOPIC_ATTEMPTS
    use_model: bool = False
    min_free_disk_gb: float = 2.0
    max_model_calls_per_package: int = 2
    monthly_model_cost_cap_usd: float = 5.0
    run_model_cost_cap_usd: float | None = None
    max_model_calls_per_run: int | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.slots_per_day <= MAX_SLOTS_PER_DAY:
            raise ValueError(f"slots_per_day must be between 1 and {MAX_SLOTS_PER_DAY}")
        if not 1 <= self.max_topic_attempts <= 5:
            raise ValueError("max_topic_attempts must be between 1 and 5")

    @property
    def runs_dir(self) -> Path:
        return self.production_dir / "runs"


def slot_for_time(now: datetime, slots_per_day: int) -> int:
    return min(slots_per_day - 1, (now.hour * slots_per_day) // 24)


def run_key(day: date, slot: int) -> str:
    return f"{day.isoformat()}-slot{slot}"


class ProductionLock:
    """Single production run at a time on this machine (stale locks are taken over)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.acquired = False

    def __enter__(self) -> "ProductionLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    pid = int(self.path.read_text().strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if _pid_alive(pid):
                    raise RuntimeError(f"Another production run is active (pid {pid}).")
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w") as handle:
                handle.write(str(os.getpid()))
            self.acquired = True
            return self
        raise RuntimeError("Could not acquire the production lock.")

    def __exit__(self, *exc: Any) -> None:
        if self.acquired:
            self.path.unlink(missing_ok=True)


def _classify_generation_error(error: BaseException) -> str:
    status = getattr(error, "status", None)
    payload = getattr(error, "payload", None) or {}
    if status == 422:
        detail = str(payload.get("error") or "")
        if "download" in detail.lower():
            return "image_download_failed"
        if "insufficient" in detail or "enough" in detail or payload.get("alternative_topics") is not None:
            return "insufficient_artworks"
        return f"studio_422:{detail or 'unprocessable'}"
    if status == 404:
        return "topic_not_found"
    if status is not None:
        return f"studio_{status}"
    name = type(error).__name__
    if isinstance(error, (OSError,)) and "space" in str(error).lower():
        return "disk_full"
    return f"generation_error:{name}"


class AutonomousProducer:
    def __init__(
        self,
        config: ProductionConfig,
        *,
        service_factory: Callable[[], Any],
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.config = config
        self._service_factory = service_factory
        self._now = now_fn
        self._service: Any | None = None
        # One guard per producer process: a quota/unavailable error opens the circuit for
        # every later slot of the run instead of re-sending the same request each time.
        self.model_guard = ModelCallGuard(
            ModelBudget(
                max_calls_per_package=config.max_model_calls_per_package,
                monthly_cost_cap_usd=config.monthly_model_cost_cap_usd,
                ledger_path=config.production_dir / "model_usage.jsonl",
                run_cost_cap_usd=config.run_model_cost_cap_usd,
                max_calls_per_run=config.max_model_calls_per_run,
            )
        )

    @property
    def service(self) -> Any:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _record_path(self, key: str) -> Path:
        return self.config.runs_dir / f"{key}.json"

    def _load_record(self, key: str) -> dict[str, Any] | None:
        path = self._record_path(key)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save(self, record: dict[str, Any]) -> None:
        record["updated_at"] = _iso(self._now())
        _atomic_write_json(self._record_path(record["run_key"]), record)

    def _package_exists(self, package_id: str) -> bool:
        return (self.config.studio_packages_dir / package_id / "manifest.json").is_file()

    def run_slot(self, day: date, slot: int, *, retry_failed: bool = False) -> dict[str, Any]:
        if not 0 <= slot < self.config.slots_per_day:
            raise ValueError(f"slot must be in [0, {self.config.slots_per_day})")
        key = run_key(day, slot)
        with ProductionLock(self.config.production_dir / ".production.lock"):
            existing = self._load_record(key)
            if existing is not None:
                state = existing.get("state")
                if state == "completed" or (state == "failed" and not retry_failed):
                    return {**existing, "duplicate_run_skipped": True}
                if state == "running" and existing.get("package_id") and self._package_exists(existing["package_id"]):
                    # Interrupted after the package was written: finish bookkeeping only.
                    existing.setdefault("events", []).append({"at": _iso(self._now()), "event": "resumed_finalize"})
                    return self._finalize(existing, existing["package_id"], resumed=True)
                if state == "running":
                    existing.setdefault("events", []).append({"at": _iso(self._now()), "event": "resumed_after_interruption"})
                record = existing
            else:
                record = {
                    "run_key": key,
                    "date": day.isoformat(),
                    "slot": slot,
                    "slots_per_day": self.config.slots_per_day,
                    "started_at": _iso(self._now()),
                    "attempts": [],
                    "events": [],
                }
            record.update({"state": "running", "pid": os.getpid(), "package_id": None})
            self._save(record)
            try:
                return self._produce(record)
            finally:
                self.release_render_resources()

    def release_render_resources(self) -> None:
        """Close the headless browser after a slot (Phase 9).

        Slots run hours apart; a kept-alive Chromium held ~0.8 GB between them on a 16 GB
        fanless laptop. The next render relaunches it lazily (about one second).
        """
        release = getattr(self._service, "release_render_resources", None)
        if callable(release):
            try:
                release()
            except Exception:  # noqa: BLE001 - cleanup must never fail a finished slot
                pass

    def _produce(self, record: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config
        free_gb = shutil.disk_usage(cfg.production_dir).free / 1e9
        if free_gb < cfg.min_free_disk_gb:
            record.update({"state": "failed", "failure_reason": f"insufficient_disk:{free_gb:.1f}GB"})
            self._save(record)
            return record
        run_started = time.perf_counter()
        attempted = [str(a.get("topic_id")) for a in record.get("attempts") or ()]
        remaining = cfg.max_topic_attempts - len(attempted)
        if remaining <= 0:
            record.update({"state": "failed", "failure_reason": "topic_attempts_exhausted"})
            self._save(record)
            return record
        t0 = time.perf_counter()
        history = load_production_history(
            runs_dir=cfg.runs_dir,
            studio_packages_dir=cfg.studio_packages_dir,
            editorial_memory_path=cfg.editorial_memory_path,
        )
        choices, skipped = rank_topics(
            cfg.topic_pool,
            history,
            now=self._now(),
            seed=record["run_key"],
            library_db=cfg.library_db,
            exclude_topic_ids=attempted,
            limit=remaining,
        )
        record["topic_selection"] = {
            "seconds": round(time.perf_counter() - t0, 3),
            "candidates": [
                {"topic_id": c.topic.get("topic_id"), "score": c.score, "breakdown": c.breakdown} for c in choices
            ],
            "skipped": skipped,
        }
        self._save(record)
        for choice in choices:
            tid = str(choice.topic.get("topic_id"))
            attempt: dict[str, Any] = {"topic_id": tid, "category": choice.topic.get("category"),
                                       "started_at": _iso(self._now())}
            a0 = time.perf_counter()
            guard = self.model_guard
            guard.start_package()
            model_events_before = len(guard.calls)
            with collect_stages() as stages, use_guard(guard):
                try:
                    package = self.service.generate_drafts(count=1, use_gemini=cfg.use_model, topic_id=tid)[0]
                except Exception as error:  # noqa: BLE001 - every failure is recorded, then bounded fallback
                    package = None
                    attempt["outcome"] = "failed"
                    attempt["failure_reason"] = _classify_generation_error(error)
                    payload = getattr(error, "payload", None)
                    if isinstance(payload, Mapping):
                        attempt["detail"] = {k: payload[k] for k in ("error", "message", "topic_id") if k in payload}
            attempt["stages"] = stages.summary()
            attempt["model_usage"] = guard.package_summary(since=model_events_before)
            if stages.counters:
                attempt["counters"] = {k: round(v, 3) for k, v in sorted(stages.counters.items())}
            attempt["seconds"] = round(time.perf_counter() - a0, 3)
            attempt["finished_at"] = _iso(self._now())
            if package is not None:
                attempt["outcome"] = "package_created"
                attempt["package_id"] = package["id"]
            record["attempts"].append(attempt)
            if package is not None:
                record["package_id"] = package["id"]
                self._save(record)  # resume point: the package exists from here on
                record["production_seconds"] = round(time.perf_counter() - run_started, 3)
                return self._finalize(record, package["id"])
            self._save(record)
        record.update({
            "state": "failed",
            "failure_reason": "no_topic_produced_a_package" if choices else "no_eligible_topic",
            "production_seconds": round(time.perf_counter() - run_started, 3),
        })
        self._save(record)
        return record

    def _finalize(self, record: dict[str, Any], package_id: str, *, resumed: bool = False) -> dict[str, Any]:
        manifest = json.loads(
            (self.config.studio_packages_dir / package_id / "manifest.json").read_text(encoding="utf-8")
        )
        readiness = classify_package(manifest, model_policy="enabled" if self.config.use_model else "disabled")
        topic = manifest.get("topic") if isinstance(manifest.get("topic"), Mapping) else {}
        last_attempt = next((a for a in reversed(record.get("attempts") or []) if a.get("package_id") == package_id), {})
        production = {
            "origin": "autonomous",
            "run_key": record["run_key"],
            "topic_id": (topic or {}).get("topic_id"),
            "topic_title": (topic or {}).get("title_en"),
            "category": (topic or {}).get("category"),
            "topic_selection": record.get("topic_selection", {}).get("candidates", [])[:3],
            "failed_attempts": [
                {"topic_id": a.get("topic_id"), "failure_reason": a.get("failure_reason")}
                for a in record.get("attempts") or () if a.get("outcome") == "failed"
            ],
            "stage_seconds": {
                "topic_selection": record.get("topic_selection", {}).get("seconds"),
                **{name: v["seconds"] for name, v in (last_attempt.get("stages") or {}).items()},
            },
            "production_seconds": record.get("production_seconds"),
            "counters": last_attempt.get("counters") or {},
            "model_usage": {k: v for k, v in (last_attempt.get("model_usage") or {}).items() if k != "events"},
            "resumed": resumed,
            **readiness,
        }
        self.service.annotate_production(package_id, production)
        record.update({
            "state": "completed",
            "package_id": package_id,
            "editorial_status": readiness["editorial_status"],
            "readiness": readiness,
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024), 1),
        })
        self._save(record)
        return record

    def run_day(self, day: date, *, up_to_slot: int | None = None, cooldown_s: float = 0.0) -> list[dict[str, Any]]:
        """Catch-up: run every slot of ``day`` (up to ``up_to_slot``) that has not completed.

        A laptop that was closed through earlier slots fills them on the next invocation;
        completed slots are skipped, so calling this repeatedly is safe.
        """
        last = self.config.slots_per_day - 1 if up_to_slot is None else min(up_to_slot, self.config.slots_per_day - 1)
        results = []
        for slot in range(last + 1):
            result = self.run_slot(day, slot)
            results.append(result)
            if cooldown_s and not result.get("duplicate_run_skipped") and slot < last:
                time.sleep(cooldown_s)  # thermal headroom between renders on a fanless laptop
        return results
