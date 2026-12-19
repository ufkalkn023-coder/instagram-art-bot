"""Artfolio autopilot: keep approved carousel stock without manual steps (owner, 2026-12-11).

One ``Autopilot.run`` call:

1. stops at once when the safety brake is engaged (see ``BRAKE_KEY``);
2. reads the queue's day-based stock; below ``min_stock_days`` it plans enough packages to
   reach ``target_stock_days`` (bounded per run); pending curated specs are always packaged,
   all of them, whatever the stock;
3. picks topics: curated packages first (e.g. Barok 01), then library-covered topics in
   lane rotation (never the same lane twice in a row). Works come only from the publish_ready
   library (owner rule 2026-12-11): a topic outside ``rotation_eligible`` is never tried, and
   a topic the library cannot fill at run time is skipped as "no coverage" (not a gate
   failure, never counted toward the brake);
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
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from src.feed_cadence import FEED_POSTS_PER_DAY
from src.autonomous_gate import GateContext, evaluate_autonomous_gate, failure_category
from src.library_coverage import rotation_eligible
from src.learning_selection import LearningPlanner, append_log
from src.publish_diversity import WINDOW_DAYS, DiversityWindow, Profile, package_ids

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = ROOT / "data" / "autopilot" / "state"
DEFAULT_CURATED_DIR = ROOT / "data" / "autopilot" / "curated"
STATE_PREFIX = "feed-queue/v1/autopilot"
PRODUCTION_KEY = f"{STATE_PREFIX}/production.json"
LIBRARY_KEY = f"{STATE_PREFIX}/library.json"  # nightly library job summary (scripts/library_nightly.py)
BRAKE_KEY = f"{STATE_PREFIX}/brake.json"
BACKUP_KEY = f"{STATE_PREFIX}/offsite_backup.json"  # weekly encrypted backup result (scripts/offsite_backup.py)
SPEC_WRITER_KEY = f"{STATE_PREFIX}/spec_writer.json"  # nightly Claude spec writer runs (scripts/spec_writer.py)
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
    # Stock days count posts at this rate, so a missing day needs this many packages.
    posts_per_day: int = FEED_POSTS_PER_DAY
    max_packages_per_run: int = 4
    # Owner decision 2026-12-14: copy comes from Claude-written curated specs, not a model.
    # With this on the autopilot packages curated specs only and never a library topic
    # (that would be a template caption the publish gate rejects as awaiting_model).
    curated_only: bool = False
    max_attempts_per_package: int = 3
    max_failures_per_topic: int = 2
    brake_after_gate_failures: int = 3
    repeat_window_days: int = 90
    rotation: tuple[str, ...] = ()
    lane_topics: Mapping[str, Sequence[str]] = field(default_factory=dict)
    coverage_skip_days: int = 14
    # Publish-side diversity (src/publish_diversity.py): a gate-passed package that breaks the
    # museum/type shares is held while up to this many other topics are tried in its slot.
    max_diversity_holds: int = 2
    diversity_skip_days: int = 7
    # Cover experiment (src/cover_experiment.py, owner decision 2026-12-18): curated packages
    # get an arm; "v2" ones a Design Library V2 cover. ARTFOLIO_DESIGN_LIBRARY_V2=autopilot.
    cover_experiment: bool = False


class CoverageMissing(Exception):
    """The publish_ready library cannot fill this topic now: skip it, not a gate failure."""


# ------------------------------------------------------------------ ports
class StudioPort(Protocol):
    def generate(self, topic: Mapping[str, Any], *, pinned_ids: Sequence[str] | None, use_model: bool) -> str: ...
    def apply_curated_copy(self, package_id: str, spec: Mapping[str, Any]) -> None: ...
    def recheck(self, package_id: str) -> None: ...
    def manifest(self, package_id: str) -> dict[str, Any]: ...
    def approve(self, package_id: str) -> None: ...
    def reject(self, package_id: str, note: str) -> None: ...
    def annotate(self, package_id: str, record: Mapping[str, Any]) -> None: ...
    def cover_experiment(self, package_id: str, spec: Mapping[str, Any], *,
                         recent_designs: Sequence[str]) -> dict[str, Any]: ...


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
def load_curated_specs(directory: Path = DEFAULT_CURATED_DIR, *, include_auto: bool = True) -> list[dict[str, Any]]:
    """Hand-written specs, then the nightly Claude spec writer's in ``auto/`` (git-ignored, so
    tests that read the tracked specs pass ``include_auto=False``)."""
    specs = []
    auto = sorted((Path(directory) / "auto").glob("*.json")) if include_auto else []
    for path in [*sorted(Path(directory).glob("*.json")), *auto]:
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec.setdefault("key", path.stem)
        specs.append(spec)
    return sorted(specs, key=lambda s: (int(s.get("order") or 999), s["key"]))


def _credit_block_span(lines: Sequence[str], credit_count: int) -> tuple[int, int] | None:
    """First run of ``credit_count`` credit lines (``<artist>, <title>, <date>. <museum>``).

    A credit is one line with a comma and a ". "; artist initials ("Hendrik Gerritsz. Pot",
    "William M. Hart") may put the first ". " before the first comma. Prose paragraphs are
    separated by blank lines, so only the credit block is a run of such lines."""
    for start in range(len(lines) - credit_count + 1):
        block = lines[start:start + credit_count]
        if all(line.strip() and ". " in line and ", " in line for line in block) and (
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


LIBRARY_LANE = "library"


def topic_lane(topic: Mapping[str, Any], lane_topics: Mapping[str, Sequence[str]] | None = None) -> str:
    """Series id, a lane named in ``lane_topics``, or the shared ``library`` lane for every
    other covered topic (so library topics take one turn between series, not one per artist)."""
    topic_id = str(topic.get("topic_id"))
    for lane, members in (lane_topics or {}).items():
        if topic_id in members:
            return lane
    return str(topic.get("series_id") or LIBRARY_LANE)


def topic_artist(topic: Mapping[str, Any]) -> str:
    from src.library_clusters import topic_artist_key

    return topic_artist_key(topic)


# Owner decision 2026-12-18: specs that share an ``order`` value (every spec-writer spec does)
# were packaged by file name, so the feed ran through the artists alphabetically. Packaging
# order is queue order, so the spread below is what the feed shows.
SPREAD_RECENT = 8  # last packages that count as recent for the spread


def spec_subject(spec: Mapping[str, Any], topic: Mapping[str, Any] | None = None) -> str:
    """Who a curated spec is about: its topic's artist, else its key without the ``-NN`` suffix."""
    artist = topic_artist(topic) if topic else ""
    if artist:
        return artist
    key = str(spec.get("key") or spec.get("topic_id") or "")
    stem, _, suffix = key.rpartition("-")
    return stem if stem and suffix.isdigit() else key


def spread_curated(specs: Sequence[Mapping[str, Any]], subject: Callable[[Mapping[str, Any]], str], *,
                   recent: Sequence[str] = ()) -> list[Mapping[str, Any]]:
    """Reorder specs inside each ``order`` value so that neighbours are about different subjects.

    Inside a group the start order is a stable hash of the key, not the alphabet. Each slot then
    takes the spec whose subject was seen least recently (never seen first), counting ``recent``
    (the subjects packaged last, oldest first); ties keep the hash order. Every spec is placed:
    the spread never drops or holds one.
    """
    groups: dict[int, list[Mapping[str, Any]]] = {}
    for spec in specs:
        groups.setdefault(int(spec.get("order") or 999), []).append(spec)
    last_seen = {name: position for position, name in enumerate(recent)}
    position = len(recent)
    ordered: list[Mapping[str, Any]] = []
    for order in sorted(groups):
        remaining = sorted(groups[order], key=lambda s: hashlib.sha256(str(s.get("key")).encode()).hexdigest())
        while remaining:
            index = min(range(len(remaining)), key=lambda i: (last_seen.get(subject(remaining[i]), -1), i))
            pick = remaining.pop(index)
            ordered.append(pick)
            last_seen[subject(pick)] = position
            position += 1
    return ordered


# Owner decision 2026-12-18: an infrastructure failure (an R2 or network timeout, a 5xx, a queue
# sync whose write outcome is uncertain, or the stale queue entry such a sync leaves) says nothing
# about the package, so it never counts toward the gate-failure brake. Two in a row end the run;
# the next scheduled run retries the same specs.
INFRA_MARKERS = ("Queue approval sync failed", "write outcome is uncertain", "ReadTimeout",
                 "ConnectTimeout", "EndpointConnectionError", "timed out",
                 "Required durable state object is unreadable")  # publication state read (publication_state)
MAX_INFRA_FAILURES_IN_A_ROW = 2


def spec_sha(spec: Mapping[str, Any]) -> str:
    """Content hash of a curated spec: a skipped spec comes back once its file changes."""
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:16]


def is_infra_failure(error: BaseException) -> bool:
    status = getattr(error, "status", None)
    if isinstance(status, int) and status >= 500:
        return True
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    text = f"{type(error).__name__} {error}"
    return any(marker in text for marker in INFRA_MARKERS)


def _coverage(topic: Mapping[str, Any]) -> int:
    value = topic.get("library_coverage")
    return value if isinstance(value, int) else 0


# Owner decision 2026-12-14: an artist topic may be produced again this many days after it
# was produced; the 90-day rule for works still keeps the returning post's works new.
ARTIST_RETURN_DAYS = 90


def returned_artists(state: Mapping[str, Any], now: datetime, days: int = ARTIST_RETURN_DAYS) -> set[str]:
    """Artist topics produced more than ``days`` ago: free to be produced again."""
    return {topic_id for topic_id, at in (state.get("artist_done_at") or {}).items()
            if (when := _parse_time(at)) is not None and when < now - timedelta(days=days)}


def used_topics(state: Mapping[str, Any], now: datetime | None = None, skip_days: int = 14,
                diversity_days: int = 7, artist_return_days: int = ARTIST_RETURN_DAYS) -> set[str]:
    """Topics done, skipped for gate failures, for coverage within ``skip_days``, or held for
    diversity within ``diversity_days``. A done artist topic (``artist_done_at``) is free again
    after ``artist_return_days``; a done entry without that time stays used."""
    now = now or utc_now()
    used = (set(state.get("done", {})) - returned_artists(state, now, artist_return_days)) | set(state.get("skipped", {}))
    for key, days in (("coverage_skipped", skip_days), ("diversity_deferred", diversity_days)):
        for topic_id, at in (state.get(key) or {}).items():
            when = _parse_time(at)
            if when is None or when >= now - timedelta(days=days):
                used.add(topic_id)
    return used


def next_topic(
    state: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    curated: Sequence[Mapping[str, Any]],
    rotation: Sequence[str],
    lane_topics: Mapping[str, Sequence[str]] | None = None,
    now: datetime | None = None,
    skip_days: int = 14,
    diversity_days: int = 7,
    within_lane: Callable[[Sequence[Mapping[str, Any]]], Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]:
    """Next (topic, curated spec or None) from library-covered topics only.

    Lanes are taken in ``rotation`` order, then any other lane with covered topics (strongest
    coverage first, the ``library`` lane last); the lane after the last one used wins, never
    the same lane twice in a row while another lane has a topic. Inside a lane the topic with
    the most coverage goes first, skipping the artist of the last package while possible.
    ``within_lane`` (learning selection, off by default) may reorder the lane's candidates;
    lane choice, eligibility and the artist rule stay as they are.
    """
    used = used_topics(state, now, skip_days, diversity_days)
    by_id = {str(t.get("topic_id")): t for t in pool}
    last = state.get("last_series")
    for spec in curated:
        topic = by_id.get(str(spec.get("topic_id")))
        if (topic is not None and spec["topic_id"] not in used and spec.get("key") not in used
                and rotation_eligible(topic)):
            return topic, spec
    lanes: dict[str, list[Mapping[str, Any]]] = {}
    for topic in pool:
        if rotation_eligible(topic) and str(topic.get("topic_id")) not in used:
            lanes.setdefault(topic_lane(topic, lane_topics), []).append(topic)
    for topics in lanes.values():
        topics.sort(key=lambda t: (-_coverage(t), str(t.get("topic_id"))))
    extra = sorted((lane for lane in lanes if lane not in rotation),
                   key=lambda lane: (lane == LIBRARY_LANE, -_coverage(lanes[lane][0]), lane))
    if not lanes:
        return None, None
    # The cycle position comes from the full lane order, so an emptied lane keeps its place.
    full = [*rotation, *extra]
    if last and last not in full:
        full.append(last)
    start = (full.index(last) + 1) if last in full else 0
    cyclic = [lane for lane in full[start:] + full[:start] if lane in lanes]
    choices = [lane for lane in cyclic if lane != last] or cyclic
    topics = lanes[choices[0]]
    last_artist = state.get("last_artist")
    fresh = [t for t in topics if not last_artist or topic_artist(t) != last_artist]
    candidates = fresh or topics
    if within_lane is not None:
        candidates = list(within_lane(candidates)) or candidates
    return candidates[0], None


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
    coverage_skips: list[str] = field(default_factory=list)
    diversity_holds: list[str] = field(default_factory=list)
    diversity_relaxed: list[str] = field(default_factory=list)
    diversity_shares: dict[str, Any] = field(default_factory=dict)
    learning: dict[str, Any] | None = None
    infra_failures: list[str] = field(default_factory=list)
    spec_skips: list[str] = field(default_factory=list)
    queue_sync: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        # A package held for diversity passed the gate: it is neither approved nor a gate failure.
        # An infrastructure failure says nothing about the package: not a gate failure either.
        failed = [a for a in self.attempts
                  if not a["passed"] and not a.get("diversity_hold") and not a.get("infra")]
        judged = [a for a in self.attempts if not a.get("infra")]
        return {
            "started_at": self.started_at,
            "action": self.action,
            "stock_days_before": self.stock_days_before,
            "needed": self.needed,
            "approved": self.approved,
            "attempts": len(self.attempts),
            "gate_failures": len(failed),
            "failure_reasons": dict(Counter(failure_category(c) for a in failed for c in a["failures"])),
            "pass_rate": round(len(self.approved) / len(judged), 3) if judged else None,
            "brake": self.brake,
            "infra_failures": self.infra_failures,
            "spec_skips": self.spec_skips,
            "notes": self.notes,
            "coverage_skips": self.coverage_skips,
            "diversity_holds": self.diversity_holds,
            "diversity_relaxed": self.diversity_relaxed,
            "diversity_shares": self.diversity_shares,
            # Present only when learning selection is on, so the flag-off summary is unchanged.
            **({"learning": self.learning} if self.learning is not None else {}),
            **({"queue_sync": self.queue_sync} if self.queue_sync is not None else {}),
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
        profile: Profile | None = None,
        learning: LearningPlanner | None = None,
        sync_queue: Callable[[], Mapping[str, Any]] | None = None,
        protected: Callable[[], Container[str]] | None = None,
    ):
        self.config = config
        self.studio = studio
        self.stock = stock
        self.history = history
        self.pool = list(pool)
        self.store = store
        self.state_dir = Path(state_dir)
        self.curated = list(curated)
        self._run_deferred: set[str] = set()
        self._infra_in_a_row = 0
        self._library_left = 0
        self.safe_composition_ids = safe_composition_ids
        self.brief_text = brief_text
        self.use_model = use_model
        self.now_fn = now_fn
        self.profile = profile  # None: no publish-side diversity check (tests, simulation)
        self.window: DiversityWindow | None = None
        # Learning selection (src/learning_selection.py): None keeps today's order exactly.
        self.learning = learning
        # Local queue against R2 (src/feed_queue_sync.py): None in tests and the simulation.
        self.sync_queue = sync_queue
        # Works the publisher refuses, read once per run. A read failure stops the run: an empty
        # set would approve packages the publisher then drops.
        self.protected = protected
        self._protected: Container[str] = frozenset()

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
            protected_ids=self._protected,
            safe_composition_ids=self.safe_composition_ids,
            research_brief_text=self.brief_text(topic),
        )

    # -------------------------------------------------------------- run
    def run(self) -> dict[str, Any]:
        now = self.now_fn()
        report = RunReport(started_at=iso(now))
        # Before the stock read, so released works do not count as queued, and before the brake:
        # publishing goes on while production is braked.
        if self.sync_queue is not None:
            try:
                report.queue_sync = dict(self.sync_queue())
            except Exception as error:  # production goes on; the daily report names it
                report.queue_sync = {"error": type(error).__name__}
                report.notes.append(f"queue sync failed: {str(error)[:200]}")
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
        state = self.load_state()
        released = brake.get("released_at")
        if released and state.get("brake_released_at") != released:
            # The owner fixed the cause: the next failure is the first again, not the third.
            state["consecutive_gate_failures"] = 0
            state["brake_released_at"] = released
            self._save_state(state)
        # Owner decision 2026-12-12: curated specs (copy written ahead, no model call) are all
        # packaged as soon as they exist, whatever the stock; only model production waits for
        # the stock threshold and the per-run bound.
        curated_pending = self._pending_curated(state, now)
        if days >= self.config.min_stock_days and not curated_pending:
            report.action = "stock_ok"
            return self._finish(report, now)
        if self.config.curated_only and not curated_pending:
            report.action = "waiting_for_specs"  # not a failure; the spec writer refills
            return self._finish(report, now)
        model_needed = (min((self.config.target_stock_days - days) * self.config.posts_per_day,
                            self.config.max_packages_per_run)
                        if days < self.config.min_stock_days and not self.config.curated_only else 0)
        report.needed = max(model_needed, curated_pending)
        report.action = "produced"
        queued = set(stock.get("excluded_artwork_ids") or [])
        if self.protected is not None:
            self._protected = self.protected()
        self.window = self._diversity_window(queued, now)
        self._spread_curated(state)
        self._run_deferred: set[str] = set()  # infrastructure failures: retried by the next run
        self._infra_in_a_row = 0
        self._library_left = model_needed  # a deferred or skipped spec never opens a library slot
        if self.learning is not None:
            self._learning_order_curated(state, now)
        for _ in range(report.needed):
            if not self._produce_one(state, stock, queued, report, now):
                break
        self._save_state(state)
        if self.window is not None:
            report.diversity_shares = {"works": self.window.total, "museum": self.window.shares("museum"),
                                       "art_type": self.window.shares("art_type")}
        if report.brake:
            report.action = "braked"
        elif not report.approved:
            report.action = "no_package"
        return self._finish(report, now)

    def _pending_curated_specs(self, state: Mapping[str, Any], now: datetime) -> list[Mapping[str, Any]]:
        """Curated specs ``next_topic`` would still pick (topic in the pool, not used, not skipped)."""
        used = used_topics(state, now, self.config.coverage_skip_days, self.config.diversity_skip_days)
        by_id = {str(t.get("topic_id")): t for t in self.pool}
        return [spec for spec in self._buildable_curated(state)
                if (topic := by_id.get(str(spec.get("topic_id")))) is not None
                and spec["topic_id"] not in used and spec.get("key") not in used
                and rotation_eligible(topic)]

    def _buildable_curated(self, state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """Curated specs minus those skipped as unbuildable whose file has not changed since."""
        skipped = state.get("spec_skipped") or {}
        return [spec for spec in self.curated
                if (skipped.get(str(spec.get("key"))) or {}).get("sha") != spec_sha(spec)]

    def _pending_curated(self, state: Mapping[str, Any], now: datetime) -> int:
        return len(self._pending_curated_specs(state, now))

    def _spread_curated(self, state: Mapping[str, Any]) -> None:
        """Spread the curated specs by subject, starting after the last packaged ones.

        Learning selection runs afterwards; without a proven topic it keeps this order.
        """
        by_id = {str(t.get("topic_id")): t for t in self.pool}

        def subject(spec: Mapping[str, Any]) -> str:
            return spec_subject(spec, by_id.get(str(spec.get("topic_id"))))

        self.curated = spread_curated(self.curated, subject, recent=self._recent_subjects(state))

    def _recent_subjects(self, state: Mapping[str, Any]) -> list[str]:
        """Subjects of the last packages, oldest first. ``done`` cannot tell: its file is key-sorted."""
        recent = state.get("recent_subjects")
        if recent is None:  # state from before this list: the artist topics still have their times
            by_id = {str(t.get("topic_id")): t for t in self.pool}
            times = state.get("artist_done_at") or {}
            recent = [topic_artist(by_id[t]) for t in sorted(times, key=times.__getitem__) if t in by_id]
        return list(recent)[-SPREAD_RECENT:]

    def _learning_order_curated(self, state: Mapping[str, Any], now: datetime) -> None:
        """Reorder pending curated specs by learned effect; packaging order is queue order.

        The owner's ``order`` field stays the outer order: learning only reorders specs that
        share an ``order`` value (the spec writer's all share the default). Specs that are not
        pending keep their place after the pending ones; next_topic skips them anyway.
        """
        assert self.learning is not None
        pending = self._pending_curated_specs(state, now)
        pending_ids = {id(spec) for spec in pending}
        groups: dict[int, list[Mapping[str, Any]]] = {}
        for spec in pending:
            groups.setdefault(int(spec.get("order") or 999), []).append(spec)
        ordered: list[Mapping[str, Any]] = []
        for order in sorted(groups):
            ordered.extend(self.learning.order(groups[order], label=f"curated:order={order}"))
        self.curated = [*ordered, *(spec for spec in self.curated if id(spec) not in pending_ids)]

    def _diversity_window(self, queued: set[str], now: datetime) -> DiversityWindow | None:
        """Works published in the last WINDOW_DAYS plus the queue (published in this order)."""
        if self.profile is None:
            return None
        horizon = now - timedelta(days=WINDOW_DAYS)
        ids: list[str] = []
        for row in self.history():
            posted = _parse_time(row.get("posted_at"))
            if posted is not None and posted >= horizon:
                ids.extend(str(i) for i in row.get("artwork_ids") or [])
        ids.extend(sorted(queued))
        return DiversityWindow.from_ids(ids, self.profile)

    def _accept(self, state: dict[str, Any], queued: set[str], report: RunReport, held: Mapping[str, Any]) -> None:
        topic, spec, attempt, manifest = held["topic"], held["spec"], held["attempt"], held["manifest"]
        topic_id = str(topic["topic_id"])
        ids = package_ids(manifest)
        queued.update(ids)
        if self.window is not None:
            self.window.add(ids, self.profile)
        state["done"][spec["key"] if spec else topic_id] = attempt["package_id"]
        if spec:
            state["done"][topic_id] = attempt["package_id"]
        subject = spec_subject(spec, topic) if spec else topic_artist(topic) or topic_id
        state["recent_subjects"] = [*self._recent_subjects(state), subject][-SPREAD_RECENT:]
        if topic.get("category") == "artist_focus":
            state.setdefault("artist_done_at", {})[topic_id] = iso(self.now_fn())
        state["last_series"] = topic_lane(topic, self.config.lane_topics)
        state["last_artist"] = topic_artist(topic) or None
        state["consecutive_gate_failures"] = 0
        if not spec:
            self._library_left -= 1
        report.approved.append({"package_id": attempt["package_id"], "topic_id": topic_id,
                                "title": manifest.get("theme_title") or topic.get("title_en"),
                                "series": topic_series(topic)})
        self._save_state(state)  # approved packages are in R2 now: a run that dies must not forget them

    def _settle_held(self, state: dict[str, Any], queued: set[str], report: RunReport,
                     held: list[dict[str, Any]]) -> bool:
        """No package fit the diversity limits: approve the one that breaks them least, reject the rest.

        Publishing never stops for diversity alone; the relaxation is reported.
        """
        if not held:
            return False
        held.sort(key=lambda h: h["overshoot"])
        best, rest = held[0], held[1:]
        try:
            self.studio.approve(best["attempt"]["package_id"])
        except Exception as error:  # approval refused: the slot stays empty, never a silent pass
            report.notes.append(f"approve failed for {best['attempt']['package_id']}: {type(error).__name__}")
            rest = held
            best = None
        for item in rest:
            self._reject_held(item, report, "autopilot: diversity, another package was chosen")
        if best is None:
            return False
        best["attempt"]["passed"] = True
        best["attempt"]["diversity_relaxed"] = True
        report.diversity_relaxed.append(str(best["topic"]["topic_id"]))
        self._log({**best["attempt"], "diversity_settled": True})
        self._accept(state, queued, report, best)
        return True

    def _reject_held(self, item: Mapping[str, Any], report: RunReport, note: str) -> None:
        try:
            self.studio.reject(item["attempt"]["package_id"], note)
        except Exception as error:  # the package stays a draft; never approved
            report.notes.append(f"reject failed for {item['attempt']['package_id']}: {type(error).__name__}")

    def _produce_one(self, state: dict[str, Any], stock: Mapping[str, Any], queued: set[str],
                     report: RunReport, now: datetime) -> bool:
        attempts = 0
        held: list[dict[str, Any]] = []
        while attempts < self.config.max_attempts_per_package:
            buildable = self._buildable_curated(state)
            # A skipped spec's topic is not produced from the library in its place either.
            blocked = self._run_deferred | {str(s.get("topic_id")) for s in self.curated if s not in buildable}
            topic, spec = next_topic(state, [t for t in self.pool if str(t.get("topic_id")) not in blocked],
                                     curated=[s for s in buildable if s.get("key") not in self._run_deferred],
                                     rotation=self.config.rotation,
                                     lane_topics=self.config.lane_topics, now=self.now_fn(),
                                     skip_days=self.config.coverage_skip_days,
                                     diversity_days=self.config.diversity_skip_days,
                                     within_lane=self.learning.pick_first if self.learning is not None else None)
            if topic is None:
                report.notes.append("no eligible topic left")
                return self._settle_held(state, queued, report, held)
            if spec is None and (self.config.curated_only or self._library_left <= 0):
                report.notes.append("curated specs used up; waiting for the spec writer")
                return self._settle_held(state, queued, report, held)
            topic_id = str(topic["topic_id"])
            attempt: dict[str, Any] = {"at": iso(self.now_fn()), "topic_id": topic_id,
                                       "series": topic_series(topic), "curated": bool(spec),
                                       "package_id": None, "passed": False, "failures": []}
            try:
                package_id = self.studio.generate(
                    topic, pinned_ids=(spec or {}).get("pinned_ids"), use_model=self.use_model and not spec)
            except CoverageMissing as missing:
                # Not a quality failure: the library cannot fill the topic. Skip it for a
                # while, keep the brake counter as it is and try the next topic.
                state.setdefault("coverage_skipped", {})[spec["key"] if spec else topic_id] = iso(self.now_fn())
                report.coverage_skips.append(topic_id)
                self._log({**attempt, "coverage_skip": True, "error": str(missing)[:300]})
                continue
            except Exception as error:  # generation refused for another reason: a failed attempt
                package_id = None
                generation_error: Exception | None = error
            else:
                generation_error = None
            attempts += 1
            try:
                if generation_error is not None:
                    raise generation_error
                attempt["package_id"] = package_id
                if spec:
                    self.studio.apply_curated_copy(package_id, spec)
                    # The edit marks the copy as manual; the gate accepts it only when the
                    # curated record is already on the manifest, so attach it before gating.
                    self.studio.annotate(package_id, {"curated_copy": spec.get("copy_record")})
                    if self.config.cover_experiment:
                        recent = list(state.get("cover_v2_recent") or [])
                        record = self.studio.cover_experiment(package_id, spec, recent_designs=recent)
                        attempt["cover_experiment"] = record
                        if record.get("design_id"):
                            state["cover_v2_recent"] = [*recent, record["design_id"]][-20:]
                self.studio.recheck(package_id)
                manifest = self.studio.manifest(package_id)
                ctx = self._gate_context(topic, {**stock, "excluded_artwork_ids": sorted(queued)}, now)
                result = evaluate_autonomous_gate(manifest, ctx)
                attempt["failures"] = result.failures
                attempt["checks"] = result.checks
                if result.advisories:
                    attempt["advisories"] = result.advisories
                self.studio.annotate(package_id, {"gate": result.to_dict(), "decided_at": iso(self.now_fn()),
                                                  **({"curated_copy": spec.get("copy_record")} if spec else {})})
                if result.passed:
                    candidate = {"topic": topic, "spec": spec, "attempt": attempt, "manifest": manifest}
                    violations = ([] if spec or self.window is None
                                  else self.window.violations(package_ids(manifest), self.profile))
                    if violations:
                        # Not a quality failure: hold it, defer the topic, try another one.
                        attempt["diversity_hold"] = True
                        attempt["diversity"] = violations
                        candidate["overshoot"] = self.window.overshoot(package_ids(manifest), self.profile)
                        held.append(candidate)
                        state.setdefault("diversity_deferred", {})[topic_id] = iso(self.now_fn())
                        report.diversity_holds.append(topic_id)
                        report.attempts.append(attempt)
                        self._log(attempt)
                        if len(held) > self.config.max_diversity_holds:
                            return self._settle_held(state, queued, report, held)
                        continue
                    self.studio.approve(package_id)
                    attempt["passed"] = True
                elif (report.queue_sync or {}).get("error") and all(
                        f.startswith("already_in_queue:") for f in result.failures):
                    # The works may be held by a rolled-back package the sync could not withdraw
                    # from R2. That is not the spec's fault: the next run settles it first.
                    attempt["infra"] = True
                    attempt["error"] = "works held in the queue while the queue sync failed"
            except Exception as error:  # generation or approval refused: a failed attempt
                code = getattr(error, "status", None) or type(error).__name__
                attempt["failures"] = attempt["failures"] or [f"production_error:{code}"]
                attempt["error"] = str(error)[:300]
                attempt["passed"] = False
                if is_infra_failure(error):
                    attempt["infra"] = True
            report.attempts.append(attempt)
            self._log(attempt)
            if attempt["passed"]:
                self._infra_in_a_row = 0
                for item in held:  # a package within the limits wins over every held one
                    self._reject_held(item, report, "autopilot: diversity, a package within the limits was chosen")
                self._accept(state, queued, report, {"topic": topic, "spec": spec, "attempt": attempt,
                                                     "manifest": manifest})
                return True
            if attempt["package_id"]:
                try:
                    self.studio.reject(attempt["package_id"], "autopilot gate: " + ", ".join(attempt["failures"][:6]))
                except Exception as error:  # the package stays a draft; never approved
                    report.notes.append(f"reject failed for {attempt['package_id']}: {type(error).__name__}")
            if attempt.get("infra"):
                # Not about the package: no brake count, no topic failure. Try the next topic
                # in this run; after two in a row stop and leave it all to the next run.
                report.infra_failures.append(spec["key"] if spec else topic_id)
                self._run_deferred.update({topic_id, *([spec["key"]] if spec else [])})
                self._infra_in_a_row += 1
                if self._infra_in_a_row >= MAX_INFRA_FAILURES_IN_A_ROW:
                    report.notes.append(f"{self._infra_in_a_row} infrastructure failures in a row "
                                        f"({attempt.get('error', '')[:120]}); run stopped, the next run retries")
                    for item in held:  # approving now would hit the same failing service
                        self._reject_held(item, report, "autopilot: infrastructure failures, run stopped")
                    return False
                continue
            self._infra_in_a_row = 0
            failures = state.setdefault("topic_failures", {})
            failures[topic_id] = int(failures.get(topic_id, 0)) + 1
            if not spec and failures[topic_id] >= self.config.max_failures_per_topic:
                state["skipped"][topic_id] = attempt["failures"][:6]
            state["consecutive_gate_failures"] = int(state.get("consecutive_gate_failures", 0)) + 1
            if spec:
                # Owner decision 2026-12-18: a curated spec that cannot be built is skipped until
                # its file changes (``spec_skipped`` keeps its content hash), and the run goes on
                # with the next curated spec, so one bad spec no longer holds every spec behind
                # it. No library topic takes its place. Three failures in a row still engage the
                # brake below; the third spec is skipped too, or it would fail first again.
                state.setdefault("spec_skipped", {})[spec["key"]] = {
                    "sha": spec_sha(spec), "at": iso(self.now_fn()), "failures": attempt["failures"][:6]}
                report.spec_skips.append(spec["key"])
                report.notes.append(f"curated spec {spec['key']} skipped: {', '.join(attempt['failures'][:3])}")
            self._save_state(state)  # a run that dies later must not judge this one again
            if state["consecutive_gate_failures"] >= self.config.brake_after_gate_failures:
                report.brake = engage_brake(
                    self.store, reason="GATE_FAILED_CONSECUTIVELY",
                    detail=f"{state['consecutive_gate_failures']} packages in a row failed the gate",
                    by="autopilot", now=self.now_fn())
                for item in held:  # the brake stops production: nothing held is approved
                    self._reject_held(item, report, "autopilot: brake engaged")
                return False
            if spec:
                if not self._pending_curated_specs(state, now):
                    return self._settle_held(state, queued, report, held)
                continue
        return self._settle_held(state, queued, report, held)

    # -------------------------------------------------------------- summary
    def _finish(self, report: RunReport, now: datetime) -> dict[str, Any]:
        if self.learning is not None:
            report.learning = self.learning.summary()
            append_log(self.learning.decisions, now=now, path=self.state_dir / "learning_selection.jsonl",
                       source="autopilot")
            self.learning.decisions.clear()
        summary = report.to_dict()
        self._log({"run": summary})
        record_production_run(self.store, summary, now=now)
        return summary


def record_production_run(store: StateStore, summary: Mapping[str, Any], *, now: datetime) -> None:
    """Append one run to the record the daily report reads; also used for runs that never finished."""
    document, etag = store.read(PRODUCTION_KEY)
    runs = [r for r in (document or {}).get("runs", [])
            if (_parse_time(r.get("started_at")) or now) >= now - timedelta(days=EVENT_RETENTION_DAYS)]
    runs.append(dict(summary))
    store.write(PRODUCTION_KEY, {"schema_version": 1, "last_run_at": iso(now), "runs": runs[-200:]}, etag)


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace(" ", "T", 1) if "T" not in str(value) else str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
