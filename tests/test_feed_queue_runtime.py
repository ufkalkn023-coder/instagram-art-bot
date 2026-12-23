"""``main.py --publish-scheduled`` from the queue claim to the durable outcome, for both queue backends."""

from datetime import datetime, timedelta

import pytest
import requests

import main
from src import feed_queue_rights, instagram_poster, r2_feed_queue, r2_media
from src.feed_queue import MAX_PACKAGE_AGE_HOURS, UNVERIFIED_REASON, PreparedFeedQueue
from tests.test_carousel_publish_pipeline import _make_carousel_content
from tests.test_feed_queue import NOW
from tests.test_feed_queue_withdraw import _states
from tests.test_feed_schedule_runtime import runtime
from tests.test_instagram_poster import FakeResponse
from tests.test_r2_feed_queue import remote


@pytest.fixture
def scheduled(monkeypatch, tmp_path):
    """``scheduled(backend, answer)`` publishes the one approved package; returns what was left behind."""
    store, _ = runtime(monkeypatch)
    for name, value in {"INSTAGRAM_ACCOUNT_ID": "123456", "INSTAGRAM_ACCESS_TOKEN": "fixture-token",
                        "ARTFOLIO_ARCHIVE_DIR": str(tmp_path / "archive"),
                        "ARTFOLIO_PUBLISH_STATUS_PATH": str(tmp_path / "status.json")}.items():
        monkeypatch.setenv(name, value)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(main, "datetime", Clock)
    content = _make_carousel_content(tmp_path, prefix="queued", approval_status="approved")
    local = PreparedFeedQueue(tmp_path / "queue")
    package = local.enqueue_package(content, now=NOW)
    sent = []

    def run(backend, answer, rights=lambda content: True):
        queue, argv = local, ["--publish-scheduled", "--prepared-queue", str(local.directory)]
        if backend == "r2":
            queue, argv = remote(tmp_path), ["--publish-scheduled"]
            queue.install(local, now=NOW)
            monkeypatch.setattr(r2_feed_queue, "R2PreparedFeedQueue", lambda *_: queue)
            monkeypatch.setattr(feed_queue_rights, "revalidate_source_rights", rights)

        def post(url, **_):
            sent.append(url)
            if url.endswith("/media_publish"):
                return answer()
            return FakeResponse(200, {"id": f"container-{len(sent)}"})

        monkeypatch.setattr(instagram_poster.requests, "post", post)
        monkeypatch.setattr(instagram_poster.requests, "get",
                            lambda *_, **__: FakeResponse(200, {"status_code": "FINISHED"}))
        code = main.main(argv)
        rows = [row for row in store.load_safety()[0].active_publication_state.posted_artworks
                if row["id"] in content.publication_ids]
        return code, _states(queue)[package], rows, [url for url in sent if url.endswith("/media_publish")]

    monkeypatch.setattr(main.image_processor, "upload_temp_media", lambda path, publication_id: r2_media.TempMediaUpload(
        f"{r2_media.OWNED_MEDIA_ROOT}/{publication_id}/20261007190000_{'a' * 32}.jpg",
        "https://media.example/slide.jpg", publication_id))
    run.sent = sent
    return run


def _lost():
    raise requests.Timeout()


@pytest.mark.parametrize("answer,code,state,status", [
    (lambda: FakeResponse(200, {"id": "fixture-media"}), 0, ("CONSUMED", "confirmed_publication"), "PUBLISHED"),
    (_lost, 1, ("QUARANTINED", UNVERIFIED_REASON), "AMBIGUOUS"),
], ids=["success", "ambiguous"])
@pytest.mark.parametrize("backend", ["local", "r2"])
def test_queue_uses_real_publication_boundary_and_fences_uncertain_package(scheduled, backend, answer, code, state, status):
    result, package, rows, published = scheduled(backend, answer)
    assert (result, package) == (code, state)
    assert len(published) == 1
    assert len(rows) == 4 and {row["status"] for row in rows} == {status}


def test_refused_source_rights_leave_nothing_to_publish(scheduled):
    """The live run waits: it never fetches a fresh work in place of the refused package."""
    code, package, rows, _ = scheduled("r2", _lost, rights=lambda content: False)
    assert code == 0 and package[0] == "QUARANTINED"
    assert rows == [] and scheduled.sent == []


@pytest.mark.xfail(strict=True, reason=(
    "run_scheduled_carousel_publish compares expires_at with the time taken before the claim, so its expiry branch "
    "can never run and a package that expires during the rights check is still published"))
def test_expiry_during_revalidation_stops_before_reservation_or_media_staging(scheduled, monkeypatch):
    def slow_check(content):
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return NOW + timedelta(hours=MAX_PACKAGE_AGE_HOURS + 24)

        monkeypatch.setattr(main, "datetime", Later)
        return True

    code, package, rows, _ = scheduled("r2", _lost, rights=slow_check)
    assert code == 1 and package[0] == "QUARANTINED"
    assert rows == [] and scheduled.sent == []
