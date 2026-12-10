"""Phase 8: autonomous production orchestration, failure handling and user-approval safety."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from src.autonomous_production import (
    AutonomousProducer,
    ProductionConfig,
    ProductionHistory,
    classify_package,
    load_production_history,
    rank_topics,
    slot_for_time,
)
from src.carousel_copy import build_curatorial_caption_bundle, classify_model_error
from src.studio.common import StudioError


def _topic(tid: str, category: str = "shared_motif", score: int = 90, artist: str = "") -> dict[str, Any]:
    crit: dict[str, Any] = {"search_queries": [tid]}
    if artist:
        crit["artist"] = artist
    return {
        "topic_id": tid,
        "title_en": f"Topic {tid.replace('_', ' ').title()} In Distinct Words {tid}",
        "category": category,
        "editorial_score": score,
        "selection_criteria": crit,
    }


POOL = [
    _topic("alpha", "shared_motif", 95),
    _topic("beta", "art_movement", 93),
    _topic("gamma", "artist_focus", 91, artist="Claude Monet"),
    _topic("delta", "geography_city", 89),
    _topic("epsilon", "emotion_human", 87),
    _topic("zeta", "historical_event", 85),
    _topic("eta", "religion_sacred", 83),
    _topic("theta", "specific_year", 81),
]


def _manifest(
    package_id: str,
    topic: dict[str, Any],
    *,
    preflight: bool = True,
    editorial: bool = True,
    research: bool = True,
    model: dict[str, Any] | None = None,
    cover_id: str | None = "cov-1",
    created_at: str = "2027-01-04T00:00:00+00:00",
) -> dict[str, Any]:
    return {
        "id": package_id,
        "status": "draft",
        "topic": topic,
        "created_at": created_at,
        "artworks": [{"id": f"{package_id}-a{i}", "artist": topic["selection_criteria"].get("artist", "")} for i in range(5)],
        "preflight": {"passed": preflight, "errors": [] if preflight else ["slide_size"]},
        "editorial_quality": {"passed": editorial, "blocking_reasons": [] if editorial else ["generic_copy"]},
        "selection_audit": {
            "research": {"sufficient": research},
            "model": model or {"requested": False, "used": False, "fallback_reason": "model_not_requested"},
            "copy_origin": "existing_gemini" if (model or {}).get("used") else "offline_template",
        },
        **({"cover_design": {"cover_id": cover_id, "engine": "cover_lab"}} if cover_id else {}),
    }


class FakeService:
    """Stands in for CarouselStudioService.generate_drafts / annotate_production."""

    def __init__(self, packages_dir: Path, behaviour: dict[str, Any] | None = None, **manifest_kwargs: Any):
        self.packages_dir = packages_dir
        self.behaviour = behaviour or {}
        self.manifest_kwargs = manifest_kwargs
        self.calls: list[str] = []
        self.annotations: dict[str, dict[str, Any]] = {}
        self.counter = 0

    def generate_drafts(self, *, count: int, use_gemini: bool, topic_id: str) -> list[dict[str, Any]]:
        self.calls.append(topic_id)
        mode = self.behaviour.get(topic_id)
        if mode == "insufficient":
            raise StudioError(422, "x", payload={"error": "Topic lacks enough relevant artworks", "alternative_topics": []})
        if mode == "download":
            raise StudioError(422, "x", payload={"error": "Image download failed for 4 candidates"})
        if mode == "render":
            raise RuntimeError("Pillow render crashed")
        self.counter += 1
        pkg_id = f"pkg-{self.counter:03d}"
        topic = next(t for t in POOL if t["topic_id"] == topic_id)
        manifest = _manifest(pkg_id, topic, **self.manifest_kwargs)
        (self.packages_dir / pkg_id).mkdir(parents=True)
        (self.packages_dir / pkg_id / "manifest.json").write_text(json.dumps(manifest))
        return [{"id": pkg_id}]

    def annotate_production(self, package_id: str, production: dict[str, Any]) -> dict[str, Any]:
        self.annotations[package_id] = production
        path = self.packages_dir / package_id / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["production"] = production
        path.write_text(json.dumps(manifest))
        return manifest

    def approve_package(self, *_: Any, **__: Any) -> None:  # pragma: no cover - must never run
        raise AssertionError("autonomous production must never approve a package")


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


def _producer(tmp_path: Path, service: FakeService, *, slots: int = 4, clock: Clock | None = None,
              use_model: bool = False) -> AutonomousProducer:
    config = ProductionConfig(
        production_dir=tmp_path / "production",
        topic_pool=POOL,
        library_db=None,
        studio_packages_dir=service.packages_dir,
        slots_per_day=slots,
        use_model=use_model,
        min_free_disk_gb=0.0,
    )
    clock = clock or Clock(datetime(2027, 1, 4, 3, tzinfo=timezone.utc))
    return AutonomousProducer(config, service_factory=lambda: service, now_fn=clock)


@pytest.fixture
def packages(tmp_path: Path) -> Path:
    d = tmp_path / "studio" / "packages"
    d.mkdir(parents=True)
    return d


# ----------------------------------------------------------------- pipeline + fallbacks
def test_insufficient_artworks_falls_back_to_next_topic_and_records_why(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    first_choice = rank_topics(POOL, ProductionHistory(), now=producer._now(), seed="2027-01-04-slot0",
                               library_db=None)[0][0].topic["topic_id"]
    service.behaviour = {first_choice: "insufficient"}
    rec = producer.run_slot(date(2027, 1, 4), 0)
    assert rec["state"] == "completed"
    assert rec["attempts"][0] == {**rec["attempts"][0], "topic_id": first_choice, "outcome": "failed",
                                  "failure_reason": "insufficient_artworks"}
    prod = service.annotations[rec["package_id"]]
    assert prod["failed_attempts"] == [{"topic_id": first_choice, "failure_reason": "insufficient_artworks"}]
    assert prod["review_required"] is True and prod["publish_status"] == "not_queued"


def test_failures_are_bounded_classified_and_cooled_down(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages, behaviour={t["topic_id"]: m for t, m in zip(POOL, ["insufficient", "download", "render"] * 3)})
    producer = _producer(tmp_path, service)
    rec = producer.run_slot(date(2027, 1, 4), 0)
    assert rec["state"] == "failed"
    assert len(service.calls) == 3  # max_topic_attempts, never an endless retry
    reasons = {a["failure_reason"] for a in rec["attempts"]}
    assert reasons <= {"insufficient_artworks", "image_download_failed", "generation_error:RuntimeError"}
    # Same slot again: no new attempts.
    again = producer.run_slot(date(2027, 1, 4), 0)
    assert again["duplicate_run_skipped"] and len(service.calls) == 3
    # Next slot: failed topics are on cooldown and not retried.
    service.behaviour = {}
    producer.run_slot(date(2027, 1, 4), 1)
    assert not set(service.calls[3:]) & set(service.calls[:3])


def test_rerun_same_slot_never_creates_duplicate(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    first = producer.run_slot(date(2027, 1, 4), 2)
    second = producer.run_slot(date(2027, 1, 4), 2)
    assert second["duplicate_run_skipped"] is True
    assert second["package_id"] == first["package_id"]
    assert len(list(packages.iterdir())) == 1


def test_interrupted_run_resumes_without_regenerating(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    rec = producer.run_slot(date(2027, 1, 4), 0)
    # Simulate a crash after the package was written but before bookkeeping finished.
    path = tmp_path / "production" / "runs" / f"{rec['run_key']}.json"
    data = json.loads(path.read_text())
    data.update({"state": "running", "pid": 999_999})
    path.write_text(json.dumps(data))
    (tmp_path / "production" / ".production.lock").write_text("999999")  # stale lock from the dead run
    resumed = producer.run_slot(date(2027, 1, 4), 0)
    assert resumed["state"] == "completed"
    assert len(service.calls) == 1
    assert any(e["event"] == "resumed_finalize" for e in resumed["events"])


def test_interrupted_before_package_retries_only_untried_topics(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    runs = tmp_path / "production" / "runs"
    runs.mkdir(parents=True)
    (runs / "2027-01-04-slot0.json").write_text(json.dumps({
        "run_key": "2027-01-04-slot0", "date": "2027-01-04", "slot": 0, "state": "running", "pid": 999_999,
        "started_at": "2027-01-04T03:00:00+00:00", "events": [],
        "attempts": [{"topic_id": "alpha", "outcome": "failed", "failure_reason": "generation_error:KeyboardInterrupt",
                      "finished_at": "2027-01-04T03:01:00+00:00"}],
    }))
    rec = producer.run_slot(date(2027, 1, 4), 0)
    assert rec["state"] == "completed" and "alpha" not in service.calls
    assert any(e["event"] == "resumed_after_interruption" for e in rec["events"])


def test_concurrent_run_is_refused_while_lock_holder_lives(tmp_path: Path, packages: Path) -> None:
    producer = _producer(tmp_path, FakeService(packages))
    lock = tmp_path / "production" / ".production.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(str(os.getpid()))
    with pytest.raises(RuntimeError, match="Another production run"):
        producer.run_slot(date(2027, 1, 4), 0)


# ----------------------------------------------------------------- readiness + model
@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"model": {"requested": True, "used": True, "headline_status": "grounded"}}, "ready_for_review"),
        ({}, "awaiting_model"),
        ({"model": {"requested": True, "used": False, "fallback_reason": "model_quota"}}, "awaiting_model"),
        ({"research": False, "model": {"requested": True, "used": True}}, "needs_research"),
        ({"editorial": False}, "editorial_blocked"),
        ({"preflight": False}, "technical_failed"),
    ],
)
def test_readiness_separates_technical_from_editorial(kwargs: dict[str, Any], expected: str) -> None:
    result = classify_package(_manifest("p", POOL[0], **kwargs), model_policy="enabled")
    assert result["editorial_status"] == expected
    assert result["review_required"] is True


def test_template_caption_is_never_labelled_as_model_copy() -> None:
    disabled = classify_package(_manifest("p", POOL[0]), model_policy="disabled")
    assert disabled["model_status"] == "disabled_by_policy"
    assert disabled["copy_origin"] == "offline_template"
    assert "template_caption:disabled_by_policy" in disabled["fallback_reasons"]
    quota = classify_package(
        _manifest("p", POOL[0], model={"requested": True, "used": False, "fallback_reason": "model_quota"}),
        model_policy="enabled",
    )
    assert quota["model_status"] == "quota"
    assert "template_caption:model_quota" in quota["fallback_reasons"]
    legacy = classify_package(_manifest("p", POOL[0], cover_id=None), model_policy="disabled")
    assert "cover:legacy_renderer" in legacy["fallback_reasons"]


class _QuotaClient:
    class models:  # noqa: N801 - mimics the google-genai client shape
        @staticmethod
        def generate_content(**_: Any) -> Any:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")


class _OfflineClient:
    class models:  # noqa: N801
        @staticmethod
        def generate_content(**_: Any) -> Any:
            raise ConnectionError("network unreachable")


def test_model_quota_and_outage_fall_back_with_explicit_reason() -> None:
    topic = POOL[0]
    works = [{"artist": "A", "title": f"T{i}", "year": "1880", "museum": "Met"} for i in range(4)]
    quota = build_curatorial_caption_bundle(topic, works, allow_gemini=True, client=_QuotaClient())
    offline = build_curatorial_caption_bundle(topic, works, allow_gemini=True, client=_OfflineClient())
    off = build_curatorial_caption_bundle(topic, works, allow_gemini=False)
    assert (quota.used_gemini, quota.model_fallback_reason) == (False, "model_quota")
    assert (offline.used_gemini, offline.model_fallback_reason) == (False, "model_unavailable")
    assert (off.used_gemini, off.model_fallback_reason) == (False, "model_not_requested")
    assert classify_model_error(RuntimeError("Rate limit")) == "model_quota"


# ----------------------------------------------------------------- topic choice
def test_recent_topic_and_artist_are_not_repeated(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    for slot in range(4):
        producer.run_slot(date(2027, 1, 4), slot)
    assert len(service.calls) == len(set(service.calls)) == 4
    history = load_production_history(runs_dir=tmp_path / "production" / "runs",
                                      studio_packages_dir=packages, editorial_memory_path=None)
    choices, skipped = rank_topics(POOL, history, now=datetime(2027, 1, 5, tzinfo=timezone.utc),
                                   seed="s", library_db=None, limit=8)
    assert not {c.topic["topic_id"] for c in choices} & set(service.calls)
    assert skipped["used_recently"] == 4


def test_category_diversity_and_user_rejection_shape_ranking(tmp_path: Path, packages: Path) -> None:
    now = datetime(2027, 1, 10, tzinfo=timezone.utc)
    base, _ = rank_topics(POOL, ProductionHistory(), now=now, seed="s", library_db=None, limit=8)
    history = ProductionHistory(recent_categories=["shared_motif", "shared_motif"],
                                category_feedback={"art_movement": -0.2})
    shaped, _ = rank_topics(POOL, history, now=now, seed="s", library_db=None, limit=8)
    score = {c.topic["topic_id"]: c.score for c in shaped}
    base_score = {c.topic["topic_id"]: c.score for c in base}
    assert score["alpha"] == pytest.approx(base_score["alpha"] - 0.30, abs=1e-3)
    assert score["beta"] == pytest.approx(base_score["beta"] - 0.20, abs=1e-3)


def test_only_explicit_user_topic_rejections_become_preferences(tmp_path: Path, packages: Path) -> None:
    for pid, decision in (
        ("p1", {"decision": "rejected", "origin": "user", "reasons": ["topic"]}),
        ("p2", {"decision": "rejected", "origin": "user", "reasons": ["cover_design"]}),
        ("p3", {"decision": "rejected", "origin": "test", "reasons": ["topic"]}),
    ):
        m = _manifest(pid, POOL[1])
        m["review_decision"] = decision
        (packages / pid).mkdir()
        (packages / pid / "manifest.json").write_text(json.dumps(m))
    history = load_production_history(runs_dir=tmp_path / "none", studio_packages_dir=packages,
                                      editorial_memory_path=None)
    assert history.category_feedback == {"art_movement": pytest.approx(-0.10)}


def test_six_slots_per_day_and_slot_bounds(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service, slots=6)
    results = producer.run_day(date(2027, 1, 4))
    assert [r["state"] for r in results] == ["completed"] * 6
    assert len(set(service.calls)) == 6
    with pytest.raises(ValueError):
        producer.run_slot(date(2027, 1, 4), 6)
    with pytest.raises(ValueError):
        ProductionConfig(production_dir=tmp_path, topic_pool=POOL, library_db=None,
                         studio_packages_dir=packages, slots_per_day=7)
    assert slot_for_time(datetime(2027, 1, 4, 23, 30, tzinfo=timezone.utc), 6) == 5
    assert slot_for_time(datetime(2027, 1, 4, 5, 59, tzinfo=timezone.utc), 4) == 0


def test_low_disk_stops_before_rendering(tmp_path: Path, packages: Path) -> None:
    service = FakeService(packages)
    producer = _producer(tmp_path, service)
    producer.config.min_free_disk_gb = 10**9
    rec = producer.run_slot(date(2027, 1, 4), 0)
    assert rec["state"] == "failed" and rec["failure_reason"].startswith("insufficient_disk")
    assert service.calls == []


def test_orchestrator_source_never_approves_or_publishes() -> None:
    source = Path("src/autonomous_production.py").read_text(encoding="utf-8")
    script = Path("scripts/run_production.py").read_text(encoding="utf-8")
    for text in (source, script):
        for forbidden in ("approve_package(", "PreparedFeedQueue", "instagram_poster", "enqueue_package("):
            assert forbidden not in text
