"""One failed attempt must not stop the Feed or daily production (audit findings Y3 and Y5, 2026-12-19)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests

import main
from src import feed_schedule, history_tracker, instagram_poster, r2_media
from src.feed_queue import CLAIM_ABANDONED_AFTER, NOT_PUBLISHED_REASON, UNVERIFIED_REASON
from src.feed_queue_sync import settle_open_outcomes
from src.production_config import ProductionConfigurationError
from tests._helpers import single_runtime
from tests.test_carousel_publish_pipeline import _make_carousel_content, _stub_publish_env
from tests.test_feed_queue import NOW as QUEUE_NOW
from tests.test_feed_queue_sync import FlakyS3, _queues, _remote
from tests.test_feed_queue_withdraw import _states
from tests.test_feed_schedule import NOW, SHA, auth, manager
from tests.test_feed_schedule_runtime import runtime
from tests.test_instagram_poster import FakeResponse

_REAL_CLEANUP = main._cleanup_authoritatively_expired_media  # single_runtime stubs it out
SETTLE_AT = QUEUE_NOW + CLAIM_ABANDONED_AFTER


# ---------------------------------------------------------------- Y3: the reservation and the schedule
def _meta(monkeypatch, phase):
    """Meta as the real client sees it; returns the list of ``media_publish`` calls."""
    publishes, created = [], []

    def post(url, **_):
        if url.endswith("/media_publish"):
            publishes.append(url)
            if phase == "ambiguous":
                raise requests.Timeout()
            return FakeResponse(200, {"id": "fixture-media"})
        created.append(url)
        if phase == "refused":
            return FakeResponse(400, {"error": {"message": "image rejected"}})
        return FakeResponse(200, {"id": f"container-{len(created)}"})

    status = {"slide_error": "ERROR", "slow": "IN_PROGRESS", "published_container": "PUBLISHED"}.get(phase, "FINISHED")
    clock = iter(range(0, 10**6, 60))
    monkeypatch.setattr(instagram_poster.requests, "post", post)
    monkeypatch.setattr(instagram_poster.requests, "get", lambda *_, **__: FakeResponse(200, {"status_code": status}))
    monkeypatch.setattr(instagram_poster, "time", SimpleNamespace(sleep=lambda _: None, monotonic=lambda: next(clock)))
    return publishes


def _continuous(store):
    manager(store).enable_continuous(expected_generation=3, approved_sha=SHA, main_sha=SHA,
                                     review_ref="operator:continuous", now=NOW - timedelta(minutes=30))


def _content(tmp_path):
    content = _make_carousel_content(tmp_path, prefix="y3", approval_status="approved")
    return replace(content, artworks=tuple({**art, "id": f"cleveland_99000{n}"} for n, art in enumerate(content.artworks)))


@pytest.fixture(params=["scheduled", "single"])
def feed(request, monkeypatch, tmp_path):
    """A continuous schedule around the real publish code; ``feed(phase)`` runs one attempt."""
    if request.param == "single":
        store, _, _, _ = single_runtime(monkeypatch, tmp_path)
        monkeypatch.setattr(main, "_cleanup_authoritatively_expired_media", _REAL_CLEANUP)
    else:
        store, _ = runtime(monkeypatch)
        monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "123456")
        monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "fixture-token")
        monkeypatch.setattr(main.image_processor, "upload_temp_media",
                            lambda path, publication_id: SimpleNamespace(public_url="https://media.example/a.jpg"))
        monkeypatch.setattr(main, "run_carousel_post", lambda args, authorization:
                            main._publish_carousel_with_idempotent_retry(_content(tmp_path), authorization=authorization))
    monkeypatch.setattr(r2_media, "cleanup_publication_media", lambda *a, **k: SimpleNamespace(complete=True))
    _continuous(store)

    def attempt(phase):
        publishes = _meta(monkeypatch, phase)
        code = main.main(["--mode", "single" if request.param == "single" else "carousel"])
        state = store.load_safety()[0]
        statuses = {row["status"] for row in state.active_publication_state.posted_artworks
                    if row["publication_id"] == state.feed_schedule_control.permits[-1].publication_id}
        return code, publishes, statuses, state.feed_schedule_control

    attempt.store = store
    return attempt


@pytest.mark.parametrize("phase", ["slide_error", "slow", "refused"])
def test_failure_before_media_publish_frees_the_schedule(feed, phase):
    code, publishes, statuses, control = feed(phase)
    assert code == 1 and publishes == []
    assert statuses == {"EXPIRED"}
    assert control.permits[-1].status == "DEFINITIVE_FAILURE" and not control.paused
    assert feed_schedule.safe_completed_attempt(control.permits[-1])
    later = NOW + timedelta(days=1)
    assert manager(feed.store).admit(auth(789, created_at=later), now=later)  # nobody had to repair anything


@pytest.mark.parametrize("phase,status,calls", [("ambiguous", "AMBIGUOUS", 1), ("published_container", "PENDING", 0)])
def test_unproven_outcome_still_locks_the_schedule(feed, phase, status, calls):
    code, publishes, statuses, control = feed(phase)
    assert code == 1 and len(publishes) == calls
    assert statuses == {status} and control.paused


def test_publisher_that_skips_the_boundary_stays_ambiguous(feed, monkeypatch):
    """A media id without the boundary callback may be a live post: never released."""
    for name in ("post_carousel_to_instagram_graph_api", "post_to_instagram_graph_api"):
        monkeypatch.setattr(instagram_poster, name, lambda **_: "media-without-boundary")
    _, _, statuses, control = feed("success")
    assert statuses == {"AMBIGUOUS"}
    later = NOW + timedelta(days=1)
    with pytest.raises(ProductionConfigurationError, match="unresolved_ambiguous"):
        manager(feed.store).admit(auth(789, created_at=later), now=later)


# ---------------------------------------------------------------- what the history proves
def _history(monkeypatch, *, publications=(), rows=(), durable=True):
    history = {"publications": list(publications), "posted_artworks": list(rows)}
    if durable:
        history["_safety_state"] = {}
    monkeypatch.setattr("src.history.queries.load_history_with_etag", lambda: (history, "etag"))
    monkeypatch.setattr("src.history.queries._validated_publications", lambda h: h["publications"])


@pytest.mark.parametrize("publications,rows,expected", [
    ([], [], "not_published"),
    ([], [{"id": "aic_1", "status": "EXPIRED"}], "not_published"),
    ([], [{"id": "aic_9", "status": "PUBLISHED"}], "not_published"),  # another package's work
    ([{"artwork_ids": ["aic_2", "aic_1"]}], [{"id": "aic_1", "status": "PUBLISHED"}], "published"),
    ([{"artwork_ids": ["aic_1", "aic_3"]}], [], "unknown"),  # one work, in a different post
    *[([], [{"id": "aic_1", "status": s}], "unknown") for s in ("PENDING", "PUBLISHING", "AMBIGUOUS", "PUBLISHED", None)],
])
def test_publication_outcome_needs_proof(monkeypatch, publications, rows, expected):
    _history(monkeypatch, publications=publications, rows=rows)
    assert history_tracker.publication_outcome(["aic_1", "aic_2"]) == expected


def test_publication_outcome_without_the_durable_state_is_unknown(monkeypatch):
    """Without R2 credentials the history reads as empty; that proves nothing."""
    _history(monkeypatch, durable=False)
    assert history_tracker.publication_outcome(["aic_1"]) == "unknown"


# ---------------------------------------------------------------- Y5: the queue and production
@pytest.fixture
def queue(tmp_path):
    local, _, ids = _queues(tmp_path, "first", "second")
    client = FlakyS3()
    remote = _remote(tmp_path / "r2", client)
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=QUEUE_NOW)
    return remote, client, ids


def _claim(remote):
    return remote.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=QUEUE_NOW)


@pytest.mark.parametrize("finish", [None, {}, {"reason": NOT_PUBLISHED_REASON}])
def test_one_failed_package_never_hides_the_stock(queue, finish):
    remote, _, _ = queue
    claim = _claim(remote)
    if finish is not None:
        remote.finish(claim.package_id, owner="run:1", successful=False, **finish)
    stock = remote.stock_status(now=SETTLE_AT, min_stock_days=7, posts_per_day=1)
    assert stock["stock_days"] == 1 and stock["reason"] == "LOW_STOCK_DAYS"
    assert set(claim.content.publication_ids) <= set(stock["excluded_artwork_ids"])  # never packaged again
    assert len(stock["unsettled"]) == (0 if finish else 1)


def test_a_running_publisher_is_not_reported_as_open(queue):
    remote, _, _ = queue
    _claim(remote)
    assert remote.stock_status(now=QUEUE_NOW + timedelta(minutes=40), min_stock_days=7)["unsettled"] == []


def test_only_open_packages_left_still_asks_for_new_ones(queue):
    remote, _, _ = queue
    _claim(remote), _claim(remote)
    stock = remote.stock_status(now=SETTLE_AT, min_stock_days=7)
    assert (stock["stock_days"], stock["reason"], stock["refill_needed"]) == (0, "EMPTY", True)


def test_finish_accepts_a_reason_only_for_failures(queue):
    remote, _, _ = queue
    claim = _claim(remote)
    for arguments in ({"successful": True, "reason": NOT_PUBLISHED_REASON}, {"successful": False, "reason": "fine"}):
        with pytest.raises(ValueError):
            remote.finish(claim.package_id, owner="run:1", **arguments)


@pytest.mark.parametrize("finished", [False, True])
@pytest.mark.parametrize("outcome,state", [
    ("published", ("CONSUMED", "confirmed_publication")),
    ("not_published", ("QUARANTINED", NOT_PUBLISHED_REASON)),
    ("unknown", None),
])
def test_history_settles_open_outcomes(queue, monkeypatch, finished, outcome, state):
    remote, _, ids = queue
    claim = _claim(remote)
    if finished:
        remote.finish(claim.package_id, owner="run:1", successful=False)
    before = _states(remote)
    monkeypatch.setattr(history_tracker, "publication_outcome",
                        lambda works: outcome if set(works) == set(claim.content.publication_ids) else "boom")
    result = settle_open_outcomes(remote, now=SETTLE_AT)
    if state is None:
        assert _states(remote) == before and not any(result.values())
    else:
        assert _states(remote) == {**before, claim.package_id: state}
        assert result[f"settled_{outcome}"] == ["first"]
    assert _states(remote)[ids["second"]] == ("READY", None)


def test_a_live_claim_is_never_settled(queue, monkeypatch):
    remote, _, _ = queue
    claim = _claim(remote)
    monkeypatch.setattr(history_tracker, "publication_outcome", lambda works: "not_published")
    settle_open_outcomes(remote, now=SETTLE_AT - timedelta(minutes=1))
    assert _states(remote)[claim.package_id][0] == "CLAIMED"


def test_settling_survives_an_unreadable_queue(queue):
    remote, client, _ = queue
    client.fail_reads = True
    assert settle_open_outcomes(remote, now=SETTLE_AT)["error"]


# ---------------------------------------------------------------- the scheduled publisher
def _run_scheduled(monkeypatch, tmp_path, remote, post, outcome):
    env = _stub_publish_env(monkeypatch, tmp_path)
    monkeypatch.setattr(history_tracker, "publication_outcome", outcome)
    monkeypatch.setattr(main, "run_carousel_preflight", lambda **_: SimpleNamespace(passed=True, errors=()))
    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", post)
    result = main.run_scheduled_carousel_publish(
        queue=remote, authorization=SimpleNamespace(key="run:1", is_scheduled_feed=True, run_id=1, run_attempt=1),
        archive_root=tmp_path / "archive", status_path=tmp_path / "status.json", now=QUEUE_NOW)
    return result, env


def _unreadable(_):
    raise RuntimeError("R2 is down")


@pytest.mark.parametrize("outcome,reason", [
    (lambda _: "not_published", NOT_PUBLISHED_REASON), (lambda _: "unknown", UNVERIFIED_REASON),
    (_unreadable, UNVERIFIED_REASON),
])
def test_scheduled_failure_records_only_what_is_proven(queue, monkeypatch, tmp_path, outcome, reason):
    remote, _, _ = queue

    def post(**_):
        raise instagram_poster.InstagramMediaProcessingError("slide never finished")

    result, _ = _run_scheduled(monkeypatch, tmp_path, remote, post, outcome)
    assert result.status == "error"
    assert ("QUARANTINED", reason) in _states(remote).values()


def test_confirmed_post_survives_a_failed_queue_write(queue, monkeypatch, tmp_path):
    remote, client, _ = queue

    def post(*, before_publish, **_):
        before_publish("parent", ())
        client.fail_put = "lost"
        return "media-1"

    result, _ = _run_scheduled(monkeypatch, tmp_path, remote, post, lambda _: "published")
    assert result.status == "published" and result.media_id == "media-1" and result.archive_dir.is_dir()
    client.fail_put = None
    assert "CLAIMED" in {state for state, _ in _states(remote).values()}
    assert settle_open_outcomes(remote, now=SETTLE_AT)["settled_published"] == ["first"]
