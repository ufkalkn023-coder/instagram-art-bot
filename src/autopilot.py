"""Artfolio autopilot: keep approved carousel stock without manual steps (owner, 2026-12-11).

One ``Autopilot.run`` call:

1. stops at once when the safety brake is engaged (see ``BRAKE_KEY``);
2. reads the queue's day-based stock; below ``min_stock_days`` it plans enough packages to
   reach ``target_stock_days`` (bounded per run);
3. picks topics: curated packages first (e.g. Barok 01), then series episodes in rotation
   (never the same series twice in a row), then other pool topics;
4. produces each package through the Studio, runs the autonomous gate
   (``src.autonomous_gate``) and approves only a package that passes every check; Studio
   approval then re-runs its own gates and puts the package in the publish queue;
5. rejects a failed package, logs the reasons and tries again; three failed packages in a
   row engage the brake.

Every attempt is appended to a local gate log; a compact summary goes to the private state
bucket so the daily report (GitHub Actions) can show produced packages, gate failures and
the brake. Paid model use stays within the existing configuration: the model is used only
when ``ARTFOLIO_GEMINI_ENABLED`` is true, under the existing model budget guard.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from src.autonomous_gate import GateContext, evaluate_autonomous_gate, failure_category
from src.series_catalog import series_topics

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = ROOT / "data" / "autopilot" / "state"
DEFAULT_CURATED_DIR = ROOT / "data" / "autopilot" / "curated"
STATE_PREFIX = "feed-queue/v1/autopilot"
PRODUCTION_KEY = f"{STATE_PREFIX}/production.json"
BRAKE_KEY = f"{STATE_PREFIX}/brake.json"
MAX_STATE_BYTES = 256_000
EVENT_RETENTION_DAYS = 14
GEMINI_ENABLED_ENV = "ARTFOLIO_GEMINI_ENABLED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def model_enabled(environ: Mapping[str, str] | None = None) -> bool:
    return (environ if environ is not None else os.environ).get(GEMINI_ENABLED_ENV, "").strip().lower() == "true"


@dataclass(frozen=True)
class AutopilotConfig:
    min_stock_days: int = 7
    target_stock_days: int = 10
    max_packages_per_run: int = 4
    max_attempts_per_package: int = 3
    max_failures_per_topic: int = 2
    brake_after_gate_failures: int = 3
    repeat_window_days: int = 90
    active_series: int = 3
    rotation: tuple[str, ...] = ()


# ------------------------------------------------------------------ ports
class StudioPort(Protocol):
    def generate(self, topic: Mapping[str, Any], *, pinned_ids: Sequence[str] | None, use_model: bool) -> str: ...
    def apply_curated_copy(self, package_id: str, spec: Mapping[str, Any]) -> None: ...
    def recheck(self, package_id: str) -> None: ...
    def manifest(self, package_id: str) -> dict[str, Any]: ...
    def approve(self, package_id: str) -> None: ...
    def reject(self, package_id: str, note: str) -> None: ...
    def annotate(self, package_id: str, record: Mapping[str, Any]) -> None: ...


class StateStore(Protocol):
    def read(self, key: str) -> tuple[dict[str, Any] | None, str | None]: ...
    def write(self, key: str, document: Mapping[str, Any], etag: str | None) -> None: ...


class LocalStateStore:
    """Directory-backed store for dry runs, simulations and tests."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def _path(self, key: str) -> Path:
        return self.directory / key.replace("/", "__")

    def read(self, key: str) -> tuple[dict[str, Any] | None, str | None]:
        path = self._path(key)
        if not path.is_file():
            return None, None
        data = path.read_bytes()
        return json.loads(data), hashlib.sha256(data).hexdigest()

    def write(self, key: str, document: Mapping[str, Any], etag: str | None) -> None:
        path = self._path(key)
        current = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if current != etag:
            raise RuntimeError("Autopilot state changed during the run")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


class R2StateStore:
    """Small JSON objects in the private queue bucket, written with ETag CAS."""

    def __init__(self, queue: Any):
        self.queue = queue  # an R2PreparedFeedQueue: reuses its bounded, verified I/O

    def read(self, key: str) -> tuple[dict[str, Any] | None, str | None]:
        data, etag = self.queue._read_object(key, MAX_STATE_BYTES, allow_missing=True)
        return (json.loads(data), etag) if data is not None else (None, None)

    def write(self, key: str, document: Mapping[str, Any], etag: str | None) -> None:
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        if len(encoded) > MAX_STATE_BYTES:
            raise ValueError("Autopilot state exceeds its bound")
        self.queue._put(key, encoded, etag=etag, content_type="application/json")


# ------------------------------------------------------------------ brake
def brake_status(store: StateStore) -> dict[str, Any]:
    document, _ = store.read(BRAKE_KEY)
    return document or {"engaged": False}


def engage_brake(store: StateStore, *, reason: str, detail: str, by: str, now: datetime) -> dict[str, Any]:
    current, etag = store.read(BRAKE_KEY)
    if current and current.get("engaged"):
        return current
    document = {"engaged": True, "reason": reason, "detail": detail, "by": by, "engaged_at": iso(now),
                "release": "python scripts/autopilot.py release-brake --apply --reason '<why it is safe>'"}
    store.write(BRAKE_KEY, document, etag)
    return document


def release_brake(store: StateStore, *, reason: str, now: datetime) -> dict[str, Any]:
    current, etag = store.read(BRAKE_KEY)
    document = {"engaged": False, "released_at": iso(now), "release_reason": reason,
                "previous": current if current and current.get("engaged") else None}
    store.write(BRAKE_KEY, document, etag)
    return document


# ------------------------------------------------------------------ curated packages
def load_curated_specs(directory: Path = DEFAULT_CURATED_DIR) -> list[dict[str, Any]]:
    specs = []
    for path in sorted(Path(directory).glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec.setdefault("key", path.stem)
        specs.append(spec)
    return sorted(specs, key=lambda s: (int(s.get("order") or 999), s["key"]))


def _credit_block_span(lines: Sequence[str], credit_count: int) -> tuple[int, int] | None:
    """First run of ``credit_count`` credit lines (``<artist>, <title>, <date>. <museum>``)."""
    for start in range(len(lines) - credit_count + 1):
        block = lines[start:start + credit_count]
        if all(line.strip() and ". " in line and "," in line.split(". ", 1)[0] for line in block) and (
                start == 0 or not lines[start - 1].strip()):
            return start, start + credit_count
    return None


def with_house_credits(caption: str, cover: Mapping[str, Any], artworks: Sequence[Mapping[str, Any]]) -> str:
    """Swap a curated caption's credit block for the house credits built from museum records.

    The preflight requires each credit as ``Artist, Title, Date, Medium, Museum`` in slide
    order (``Cover:`` then ``1.``..``N.``); the curated file writes shorter credits. Only
    that block is replaced, from the same museum records the slides use (original date
    forms kept); every other line of the curated text stays as written.
    """
    from src.carousel_caption import format_cover_credit, format_ordered_museum_credits

    lines = caption.split("\n")
    if any(line.startswith("Cover: ") or line.startswith("1. ") for line in lines):
        return caption
    span = _credit_block_span(lines, 1 + len(artworks))
    if span is None:
        return caption
    credits = [format_cover_credit(cover), *format_ordered_museum_credits(artworks).split("\n")]
    return "\n".join(lines[:span[0]] + credits + lines[span[1]:])


# ------------------------------------------------------------------ topic rotation
def topic_series(topic: Mapping[str, Any]) -> str:
    return str(topic.get("series_id") or f"category:{topic.get('category') or 'other'}")


def next_topic(
    state: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    curated: Sequence[Mapping[str, Any]],
    rotation: Sequence[str],
    active_series: int,
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]:
    """Next (topic, curated spec or None). Same series never twice in a row while avoidable."""
    used = set(state.get("done", {})) | set(state.get("skipped", {}))
    by_id = {str(t.get("topic_id")): t for t in pool}
    last = state.get("last_series")
    for spec in curated:
        topic = by_id.get(str(spec.get("topic_id")))
        if topic is not None and spec["topic_id"] not in used and spec.get("key") not in used:
            return topic, spec
    groups = series_topics(list(pool))
    remaining = {s: [t for t in groups.get(s, []) if t["topic_id"] not in used] for s in rotation}
    active = [s for s in rotation if remaining.get(s)][:active_series]
    start = (active.index(last) + 1) if last in active else 0
    choices = [s for s in active[start:] + active[:start] if s != last]
    if choices:
        return remaining[choices[0]][0], None
    fallback = [t for t in pool if not t.get("series_id") and t["topic_id"] not in used
                and t.get("verification_status") == "verified_ready" and topic_series(t) != last]
    if fallback:
        fallback.sort(key=lambda t: (-int(t.get("editorial_score") or 0), str(t["topic_id"])))
        return fallback[0], None
    if active:  # the same series twice only when nothing else is left
        return remaining[active[0]][0], None
    return None, None


# ------------------------------------------------------------------ runner
@dataclass
class RunReport:
    started_at: str
    action: str = "none"
    stock_days_before: int | None = None
    needed: int = 0
    approved: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    brake: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        failed = [a for a in self.attempts if not a["passed"]]
        return {
            "started_at": self.started_at,
            "action": self.action,
            "stock_days_before": self.stock_days_before,
            "needed": self.needed,
            "approved": self.approved,
            "attempts": len(self.attempts),
            "gate_failures": len(failed),
            "failure_reasons": dict(Counter(failure_category(c) for a in failed for c in a["failures"])),
            "pass_rate": round(len(self.approved) / len(self.attempts), 3) if self.attempts else None,
            "brake": self.brake,
            "notes": self.notes,
        }


class Autopilot:
    def __init__(
        self,
        config: AutopilotConfig,
        *,
        studio: StudioPort,
        stock: Callable[[], Mapping[str, Any]],
        history: Callable[[], Sequence[Mapping[str, Any]]],
        pool: Sequence[Mapping[str, Any]],
        store: StateStore,
        state_dir: Path = DEFAULT_STATE_DIR,
        curated: Sequence[Mapping[str, Any]] = (),
        safe_composition_ids: set[str] | None = None,
        brief_text: Callable[[Mapping[str, Any]], str] = lambda topic: "",
        use_model: bool = False,
        now_fn: Callable[[], datetime] = utc_now,
    ):
        self.config = config
        self.studio = studio
        self.stock = stock
        self.history = history
        self.pool = list(pool)
        self.store = store
        self.state_dir = Path(state_dir)
        self.curated = list(curated)
        self.safe_composition_ids = safe_composition_ids
        self.brief_text = brief_text
        self.use_model = use_model
        self.now_fn = now_fn

    # -------------------------------------------------------------- local state
    @property
    def _state_path(self) -> Path:
        return self.state_dir / "rotation.json"

    def load_state(self) -> dict[str, Any]:
        if self._state_path.is_file():
            return json.loads(self._state_path.read_text(encoding="utf-8"))
        return {"done": {}, "skipped": {}, "topic_failures": {}, "last_series": None,
                "consecutive_gate_failures": 0}

    def _save_state(self, state: Mapping[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._state_path)

    def _log(self, record: Mapping[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with (self.state_dir / "gate_log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")

    # -------------------------------------------------------------- context
    def _gate_context(self, topic: Mapping[str, Any], stock: Mapping[str, Any], now: datetime) -> GateContext:
        horizon = now - timedelta(days=self.config.repeat_window_days)
        recent: set[str] = set()
        for row in self.history():
            posted = _parse_time(row.get("posted_at"))
            if posted is not None and posted >= horizon:
                recent.update(str(i) for i in row.get("artwork_ids") or [])
        return GateContext(
            recent_published_ids=frozenset(recent),
            queued_ids=frozenset(str(i) for i in stock.get("excluded_artwork_ids") or []),
            safe_composition_ids=self.safe_composition_ids,
            research_brief_text=self.brief_text(topic),
        )

    # -------------------------------------------------------------- run
    def run(self) -> dict[str, Any]:
        now = self.now_fn()
        report = RunReport(started_at=iso(now))
        brake = brake_status(self.store)
        if brake.get("engaged"):
            report.action = "braked"
            report.brake = brake
            return self._finish(report, now)
        stock = dict(self.stock())
        days = stock.get("stock_days")
        report.stock_days_before = days
        if stock.get("reason") in {"CLAIMED_PRESENT", "QUARANTINED_PRESENT"} or days is None:
            report.action = "waiting_for_queue"
            report.notes.append(f"queue not ready for additions: {stock.get('reason')}")
            return self._finish(report, now)
        if days >= self.config.min_stock_days:
            report.action = "stock_ok"
            return self._finish(report, now)
        report.needed = min(self.config.target_stock_days - days, self.config.max_packages_per_run)
        report.action = "produced"
        state = self.load_state()
        queued = set(stock.get("excluded_artwork_ids") or [])
        for _ in range(report.needed):
            if not self._produce_one(state, stock, queued, report, now):
                break
        self._save_state(state)
        if report.brake:
            report.action = "braked"
        elif not report.approved:
            report.action = "no_package"
        return self._finish(report, now)

    def _produce_one(self, state: dict[str, Any], stock: Mapping[str, Any], queued: set[str],
                     report: RunReport, now: datetime) -> bool:
        for _ in range(self.config.max_attempts_per_package):
            topic, spec = next_topic(state, self.pool, curated=self.curated, rotation=self.config.rotation,
                                     active_series=self.config.active_series)
            if topic is None:
                report.notes.append("no eligible topic left")
                return False
            topic_id = str(topic["topic_id"])
            attempt: dict[str, Any] = {"at": iso(self.now_fn()), "topic_id": topic_id,
                                       "series": topic_series(topic), "curated": bool(spec),
                                       "package_id": None, "passed": False, "failures": []}
            try:
                package_id = self.studio.generate(
                    topic, pinned_ids=(spec or {}).get("pinned_ids"), use_model=self.use_model and not spec)
                attempt["package_id"] = package_id
                if spec:
                    self.studio.apply_curated_copy(package_id, spec)
                self.studio.recheck(package_id)
                manifest = self.studio.manifest(package_id)
                ctx = self._gate_context(topic, {**stock, "excluded_artwork_ids": sorted(queued)}, now)
                result = evaluate_autonomous_gate(manifest, ctx)
                attempt["failures"] = result.failures
                attempt["checks"] = result.checks
                self.studio.annotate(package_id, {"gate": result.to_dict(), "decided_at": iso(self.now_fn()),
                                                  **({"curated_copy": spec.get("copy_record")} if spec else {})})
                if result.passed:
                    self.studio.approve(package_id)
                    attempt["passed"] = True
            except Exception as error:  # generation or approval refused: a failed attempt
                code = getattr(error, "status", None) or type(error).__name__
                attempt["failures"] = attempt["failures"] or [f"production_error:{code}"]
                attempt["error"] = str(error)[:300]
                attempt["passed"] = False
            report.attempts.append(attempt)
            self._log(attempt)
            if attempt["passed"]:
                manifest_ids = {str(a.get("canonical_id") or a.get("id"))
                                for a in [manifest.get("cover_artwork") or {}, *manifest.get("artworks", [])]}
                queued.update(i for i in manifest_ids if i and i != "None")
                state["done"][spec["key"] if spec else topic_id] = attempt["package_id"]
                if spec:
                    state["done"][topic_id] = attempt["package_id"]
                state["last_series"] = topic_series(topic)
                state["consecutive_gate_failures"] = 0
                report.approved.append({"package_id": attempt["package_id"], "topic_id": topic_id,
                                        "title": manifest.get("theme_title") or topic.get("title_en"),
                                        "series": topic_series(topic)})
                return True
            if attempt["package_id"]:
                try:
                    self.studio.reject(attempt["package_id"], "autopilot gate: " + ", ".join(attempt["failures"][:6]))
                except Exception as error:  # the package stays a draft; never approved
                    report.notes.append(f"reject failed for {attempt['package_id']}: {type(error).__name__}")
            failures = state.setdefault("topic_failures", {})
            failures[topic_id] = int(failures.get(topic_id, 0)) + 1
            if not spec and failures[topic_id] >= self.config.max_failures_per_topic:
                state["skipped"][topic_id] = attempt["failures"][:6]
            state["consecutive_gate_failures"] = int(state.get("consecutive_gate_failures", 0)) + 1
            if state["consecutive_gate_failures"] >= self.config.brake_after_gate_failures:
                report.brake = engage_brake(
                    self.store, reason="GATE_FAILED_CONSECUTIVELY",
                    detail=f"{state['consecutive_gate_failures']} packages in a row failed the gate",
                    by="autopilot", now=self.now_fn())
                return False
            if spec:
                # A curated package is fixed content: never fall through to another topic in
                # its place. Stop this run; repeated failures engage the brake and the report.
                report.notes.append(f"curated package {spec['key']} failed: {', '.join(attempt['failures'][:3])}")
                return False
        return False

    # -------------------------------------------------------------- summary
    def _finish(self, report: RunReport, now: datetime) -> dict[str, Any]:
        summary = report.to_dict()
        self._log({"run": summary})
        document, etag = self.store.read(PRODUCTION_KEY)
        runs = [r for r in (document or {}).get("runs", [])
                if (_parse_time(r.get("started_at")) or now) >= now - timedelta(days=EVENT_RETENTION_DAYS)]
        runs.append(summary)
        self.store.write(PRODUCTION_KEY, {"schema_version": 1, "last_run_at": iso(now), "runs": runs[-200:]}, etag)
        return summary


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace(" ", "T", 1) if "T" not in str(value) else str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
