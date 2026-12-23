"""The live publisher, run through ``main.py --publish-scheduled``: one good run and every failure branch.

Each test asks the same three questions: was anything published twice, are the works free or still
locked, and what was stored (reservation, queue package, schedule permit). Meta, the R2 media bucket
and the preflight are stubs; the durable state, the queue and the publish code are the real ones.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import main
from src import history_tracker, instagram_poster, r2_media
from src.feed_queue import NOT_PUBLISHED_REASON, UNVERIFIED_REASON, PreparedFeedQueue
from tests.test_carousel_publish_pipeline import _make_carousel_content
from tests.test_feed_queue_withdraw import _states
from tests.test_feed_schedule import NOW, SHA, auth, manager
from tests.test_feed_schedule_runtime import runtime
from tests.test_instagram_poster import FakeResponse

SLIDES = 4
FREED = ("QUARANTINED", NOT_PUBLISHED_REASON)
UNPROVEN = ("QUARANTINED", UNVERIFIED_REASON)


class _Meta:
    """The Graph API behind the real client. ``publish`` is the ``media_publish`` answer or an error;
    ``lost`` is how many container creation calls lose their connection first."""

    def __init__(self):
        self.publish = FakeResponse(200, {"id": "fixture-media"})
        self.lost = 0
        self.created, self.published = [], []  # request payloads

    def post(self, url, *, data, **_):
        if url.endswith("/media_publish"):
            self.published.append(data)
            if isinstance(self.publish, Exception):
                raise self.publish
            return self.publish
        if self.lost:
            self.lost -= 1
            raise requests.ConnectionError()
        self.created.append(data)
        return FakeResponse(200, {"id": f"container-{len(self.created)}"})


@pytest.fixture
def live(monkeypatch, tmp_path):
    """``live.run()`` is one admitted scheduled run with one approved package in the queue."""
    store, _ = runtime(monkeypatch)
    manager(store).enable_continuous(expected_generation=3, approved_sha=SHA, main_sha=SHA,
                                     review_ref="operator:continuous", now=NOW - timedelta(minutes=30))
    for name, value in {"INSTAGRAM_ACCOUNT_ID": "123456", "INSTAGRAM_ACCESS_TOKEN": "fixture-token",
                        "ARTFOLIO_ARCHIVE_DIR": str(tmp_path / "archive"),
                        "ARTFOLIO_PUBLISH_STATUS_PATH": str(tmp_path / "status.json")}.items():
        monkeypatch.setenv(name, value)
    meta = _Meta()
    monkeypatch.setattr(instagram_poster.requests, "post", meta.post)
    monkeypatch.setattr(instagram_poster.requests, "get",
                        lambda *_, **__: FakeResponse(200, {"status_code": "FINISHED"}))
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _: None)
    monkeypatch.setattr(main, "run_carousel_preflight", lambda **_: SimpleNamespace(passed=True, errors=()))
    uploaded, slides, deleted, cleaned = [], [], [], []

    def upload(path, publication_id):
        slides.append(Path(path).name)
        uploaded.append(r2_media.TempMediaUpload(
            f"{r2_media.OWNED_MEDIA_ROOT}/{publication_id}/20261004171700_{len(uploaded):032x}.jpg",
            f"https://media.example/{len(uploaded)}.jpg", publication_id))
        return uploaded[-1]

    monkeypatch.setattr(main.image_processor, "upload_temp_media", upload)
    monkeypatch.setattr(r2_media, "cleanup_temp_media_upload", lambda item, *, reason: not deleted.append(item))
    monkeypatch.setattr(r2_media, "cleanup_publication_media",
                        lambda publication_id, *, reason: cleaned.append(reason) or SimpleNamespace(complete=True))

    prepared = _make_carousel_content(tmp_path, prefix="live", approval_status="approved")
    prepared = replace(prepared, artworks=tuple(
        {**art, "id": f"cleveland_99100{n}"} for n, art in enumerate(prepared.artworks)))
    queue = PreparedFeedQueue(tmp_path / "queue")
    package = queue.enqueue_package(prepared, now=datetime.now(timezone.utc))

    def run():
        code = main.main(["--publish-scheduled", "--prepared-queue", str(queue.directory)])
        state = store.load_safety()[0]
        control = state.feed_schedule_control
        rows = [row for row in state.active_publication_state.posted_artworks
                if row["publication_id"] == control.permits[-1].publication_id]
        assert len(rows) == SLIDES
        return SimpleNamespace(code=code, rows=rows, control=control, permit=control.permits[-1],
                               statuses={row["status"] for row in rows}, package=_states(queue)[package])

    def next_day():
        """The next scheduled run, as the cadence would send it."""
        later = NOW + timedelta(days=1)
        return manager(store).admit(auth(789, created_at=later), now=later)

    return SimpleNamespace(run=run, meta=meta, uploaded=uploaded, slides=slides, deleted=deleted, cleaned=cleaned,
                           store=store, content=prepared, artwork_ids=prepared.publication_ids, next_day=next_day)


def _assert_freed(live, result, reason):
    """Proven not published: the works, the package and the schedule are all released."""
    assert result.code == 1 and result.statuses == {"EXPIRED"}
    assert {row["expiration_reason"] for row in result.rows} == {reason}
    assert history_tracker.publication_outcome(live.artwork_ids) == "not_published"
    assert not set(live.artwork_ids) & history_tracker.get_posted_ids()
    assert result.package == FREED
    assert result.permit.status == "DEFINITIVE_FAILURE" and not result.control.paused
    assert live.next_day()  # nobody had to repair anything


def _assert_locked(live, result, status):
    """The post may be live: nothing may use these works and the schedule waits for an operator."""
    assert result.code == 1 and result.statuses == {status}
    assert history_tracker.publication_outcome(live.artwork_ids) == "unknown"
    assert set(live.artwork_ids) <= history_tracker.get_posted_ids()
    assert result.package == UNPROVEN
    assert result.permit.status == "AMBIGUOUS" and result.control.paused


def test_a_good_run_publishes_the_package_once_in_its_own_order(live):
    result = live.run()
    assert result.code == 0 and result.statuses == {"PUBLISHED"} and len(live.meta.published) == 1
    assert result.package == ("CONSUMED", "confirmed_publication")
    assert result.permit.status == "SUCCESS" and not result.control.paused
    assert live.slides == [f"media-{n}.jpg" for n in range(SLIDES)]  # the queue's numbering, cover first
    *children, parent = live.meta.created
    assert [child["image_url"] for child in children] == [upload.public_url for upload in live.uploaded]
    assert parent["children"].split(",") == [f"container-{n + 1}" for n in range(SLIDES)]
    assert parent["caption"] == live.content.caption and "location_id" not in parent  # museum tagging is off
    assert live.meta.published == [{"creation_id": f"container-{SLIDES + 1}"}]
    assert [row["id"] for row in result.rows] == list(live.artwork_ids)
    assert [row.get("featured_position") for row in result.rows] == [None, 1, 2, 3]
    assert live.cleaned == []  # Instagram may still be reading the media


@pytest.mark.parametrize("answer,stored", [
    ("https://www.instagram.com/p/example/", "https://www.instagram.com/p/example/"),
    (None, None),
    ("http://www.instagram.com/p/example/", None),
    (RuntimeError("lookup failed"), None),
], ids=["valid", "missing", "not_https", "lookup_raises"])
def test_permalink_lookup_never_changes_the_confirmation(live, monkeypatch, answer, stored):
    asked = []

    def lookup(media_id, _token):
        asked.append(media_id)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(instagram_poster, "get_instagram_permalink", lookup)
    result = live.run()
    assert result.code == 0 and result.statuses == {"PUBLISHED"} and asked == ["fixture-media"]
    receipt = next(record for record in live.store.load_receipts()[0].records
                   if record.publication_id == result.permit.publication_id)
    assert (receipt.instagram_media_id, receipt.permalink) == ("fixture-media", stored)


@pytest.mark.parametrize("uploads_before_failure", [0, 2])
def test_failed_media_upload_never_reaches_meta(live, monkeypatch, uploads_before_failure):
    upload = main.image_processor.upload_temp_media

    def failing(path, publication_id):
        if len(live.uploaded) == uploads_before_failure:
            raise RuntimeError("R2 upload failed")
        return upload(path, publication_id)

    monkeypatch.setattr(main.image_processor, "upload_temp_media", failing)
    result = live.run()
    assert live.meta.created == [] and live.meta.published == []
    assert live.deleted == live.uploaded[::-1]  # only this run's finished uploads are rolled back
    assert live.cleaned == ["pre_meta_staging_failure"]
    _assert_freed(live, result, "pre_meta_staging_failure")


def test_retry_stops_when_another_process_holds_the_works(live, monkeypatch):
    """A try that failed safely is not repeated once the unit crossed the boundary elsewhere.

    The real client never leaves a retry to this loop (it retries inside one attempt and marks the
    error exhausted), so the transient error is raised here directly.
    """
    calls = []

    def transient(**_):
        calls.append(1)
        history, _ = history_tracker.load_history_with_etag()
        ours = next(row for row in history["posted_artworks"] if row["id"] in live.artwork_ids)
        history_tracker.start_publication_attempt(live.artwork_ids, "container-elsewhere", authorization=auth(),
                                                  expected_publication_id=ours["publication_id"])
        raise instagram_poster.InstagramTransientError("HTTP 503", status_code=503)

    monkeypatch.setattr(instagram_poster, "post_carousel_to_instagram_graph_api", transient)
    result = live.run()
    assert len(calls) == 1 and live.meta.published == []
    assert live.cleaned == []  # the other attempt may still need the media
    _assert_locked(live, result, "PUBLISHING")
    assert {row["container_id"] for row in result.rows} == {"container-elsewhere"}


def test_lost_connections_before_the_boundary_publish_once(live):
    """The client's own retries end inside one attempt: still one parent and one ``media_publish``."""
    live.meta.lost = instagram_poster.MAX_TRANSIENT_RETRIES
    result = live.run()
    assert result.code == 0 and result.statuses == {"PUBLISHED"}
    assert len(live.meta.created) == SLIDES + 1 and len(live.meta.published) == 1


def _rate_limited(live, **error):
    live.meta.publish = FakeResponse(429, {"error": {"message": "too many publishing actions", **error}})
    return live.run()


@pytest.mark.parametrize("error", [
    {"code": 9, "error_subcode": 2207042},
    {"code": 17},
    {"code": 613},
    {"code": 80002},
], ids=["daily_publishing_limit", "user_limit", "custom_limit", "instagram_account_limit"])
def test_rate_limited_media_publish_frees_the_works(live, error):
    """Meta documents these limits as a refused call, so the post cannot be live."""
    result = _rate_limited(live, **error)
    assert len(live.meta.published) == 1 and len(live.meta.created) == SLIDES + 1  # asked once, never again
    assert live.cleaned == ["definitive_media_publish_rejection"]
    _assert_freed(live, result, "definitive_media_publish_rejection:InstagramAPIError")


def test_rate_limited_works_stay_locked_when_the_release_is_not_written(live, monkeypatch):
    monkeypatch.setattr(history_tracker, "mark_publication_not_published", _failed_write)
    result = _rate_limited(live, code=80002)
    assert len(live.meta.published) == 1 and live.cleaned == []
    _assert_locked(live, result, "PUBLISHING")


@pytest.mark.parametrize("error", [
    {"code": 4, "error_subcode": 2207051},
    {"code": 4},
    {"code": 9},
    {"code": 17, "error_subcode": 2207051},
    {"code": "17"},
    {"code": 17, "error_subcode": "2207051"},
    {"code": 190},
    {},
], ids=["action_blocked", "app_limit", "unknown_subcode", "blocked_under_another_code", "text_code", "text_subcode",
        "expired_token", "no_code"])
def test_unproven_429_from_media_publish_keeps_the_lock_and_is_never_retried(live, error):
    """"Action blocked" (4/2207051) has come back for posts that were live, so a bare 429 proves nothing."""
    result = _rate_limited(live, **error)
    assert len(live.meta.published) == 1 and len(live.meta.created) == SLIDES + 1
    assert live.cleaned == []
    _assert_locked(live, result, "AMBIGUOUS")
    assert {row["container_id"] for row in result.rows} == {f"container-{SLIDES + 1}"}  # reconciliation needs it


@pytest.mark.parametrize("answer", [
    FakeResponse(500, {"error": {"message": "limit", "code": 9, "error_subcode": 2207042}}),
    FakeResponse(503, {"error": {"message": "limit", "code": 80002}}),
    FakeResponse(429, json_error=True),
    FakeResponse(200, {}),
    requests.Timeout(),
    requests.ConnectionError(),
], ids=["http_500", "http_503", "malformed_429", "no_media_id", "timeout", "connection_lost"])
def test_uncertain_answers_from_media_publish_keep_the_lock(live, answer):
    live.meta.publish = answer
    result = live.run()
    assert len(live.meta.published) == 1 and live.cleaned == []
    _assert_locked(live, result, "AMBIGUOUS")


@pytest.mark.parametrize("landed", [False, True], ids=["write_refused", "write_landed_answer_lost"])
def test_failed_boundary_write_publishes_nothing(live, monkeypatch, landed):
    start = history_tracker.start_publication_attempt

    def failing(*args, **kwargs):
        if landed:
            start(*args, **kwargs)
        raise OSError("history write response lost")

    monkeypatch.setattr(history_tracker, "start_publication_attempt", failing)
    result = live.run()
    assert len(live.meta.created) == SLIDES + 1 and live.meta.published == []
    assert live.cleaned == ["pre_publish_boundary_failure"]
    _assert_freed(live, result, "pre_publish_boundary_failure")


@pytest.mark.parametrize("status", [400, 403])
@pytest.mark.parametrize("error", [
    {"code": 4, "error_subcode": 2207051},
    {"code": 200, "error_subcode": 2207051},
    {"code": 4, "error_subcode": "2207051"},
], ids=["action_blocked", "blocked_under_another_code", "text_subcode"])
def test_blocked_action_keeps_the_lock_whatever_the_status(live, status, error):
    """Meta documents "action blocked" with 400; other publishers got it with 403 for posts that were live."""
    live.meta.publish = FakeResponse(status, {"error": {"message": "action is blocked", **error}})
    result = live.run()
    assert len(live.meta.published) == 1 and live.cleaned == []
    _assert_locked(live, result, "AMBIGUOUS")
    assert {row["container_id"] for row in result.rows} == {f"container-{SLIDES + 1}"}


def test_transient_error_after_the_boundary_would_keep_the_lock(live, monkeypatch):
    """The client never raises one there today; if it ever does, it proves nothing."""
    def transient(*_):
        raise instagram_poster.InstagramTransientError("HTTP 429", status_code=429, error_code=80002)

    monkeypatch.setattr(instagram_poster, "_publish_container", transient)
    result = live.run()
    assert live.cleaned == []
    _assert_locked(live, result, "AMBIGUOUS")


@pytest.mark.parametrize("status,error", [
    (400, {}),
    (400, {"code": 9, "error_subcode": 2207042}),
    (400, {"code": 36003, "error_subcode": 2207009}),
    (401, {"code": 190}),
    (403, {"code": 10}),
], ids=["no_code", "daily_publishing_limit", "bad_aspect_ratio", "expired_token", "no_permission"])
def test_definitive_rejection_after_the_boundary_frees_the_works(live, status, error):
    live.meta.publish = FakeResponse(status, {"error": {"message": "media could not be published", **error}})
    result = live.run()
    assert len(live.meta.published) == 1  # asked once, refused once, never asked again
    assert live.cleaned == ["definitive_media_publish_rejection"]
    _assert_freed(live, result, "definitive_media_publish_rejection:"
                 + ("InstagramAuthError" if error.get("code") == 190 else "InstagramAPIError"))


def test_unexpected_error_after_the_boundary_keeps_the_lock(live):
    """A broken answer body is neither a Timeout nor a ConnectionError, and the post may be live."""
    live.meta.publish = requests.exceptions.ChunkedEncodingError("answer cut off")
    result = live.run()
    assert len(live.meta.published) == 1 and live.cleaned == []
    _assert_locked(live, result, "AMBIGUOUS")
    assert {row["ambiguity_reason"] for row in result.rows} == {"unexpected_post_boundary_error:ChunkedEncodingError"}


def _failed_write(*_, **__):
    raise RuntimeError("R2 write failed")


def test_unrecorded_media_id_is_repaired_by_the_confirmation(live, monkeypatch):
    monkeypatch.setattr(history_tracker, "record_publish_response", _failed_write)
    result = live.run()
    assert result.code == 0 and len(live.meta.published) == 1
    assert result.statuses == {"PUBLISHED"} and {row["media_id"] for row in result.rows} == {"fixture-media"}
    assert result.package == ("CONSUMED", "confirmed_publication")
    assert result.permit.status == "SUCCESS" and not result.control.paused


def test_live_post_keeps_its_lock_when_neither_write_lands(live, monkeypatch):
    monkeypatch.setattr(history_tracker, "record_publish_response", _failed_write)
    monkeypatch.setattr(history_tracker, "confirm_carousel_publication", _failed_write)
    result = live.run()
    assert len(live.meta.published) == 1 and live.cleaned == []
    _assert_locked(live, result, "PUBLISHING")
    assert {row["container_id"] for row in result.rows} == {f"container-{SLIDES + 1}"}
