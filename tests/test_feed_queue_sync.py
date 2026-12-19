"""The local queue must never hold a spec hostage: rollback on a failed R2 write, then reconcile."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from botocore.exceptions import ReadTimeoutError
from PIL import Image

import scripts.studio as studio_cli
from src.carousel_studio_server import StudioError
from src.feed_queue import MAX_MANIFEST_PACKAGES, WITHDRAWN_REASON, PreparedFeedQueue
from src.feed_queue_sync import RELEASE_AFTER, reconcile_local_queue
from src.publication_state import StateConfiguration
from src.r2_feed_queue import MANIFEST_KEY, R2PreparedFeedQueue
from tests.test_feed_queue import NOW
from tests.test_feed_queue_withdraw import _approved, _states
from tests.test_r2_feed_queue import MemoryS3

CONFIG = StateConfiguration("account", "private-state", "key", "secret")
LATER = NOW + RELEASE_AFTER + timedelta(minutes=1)


class FlakyS3(MemoryS3):
    """``fail_put``: None, "lost" (nothing stored) or "landed" (stored, the answer is lost)."""

    def __init__(self):
        super().__init__()
        self.fail_put = None
        self.fail_reads = False

    def get_object(self, **kwargs):
        if self.fail_reads:
            raise ReadTimeoutError(endpoint_url="https://test.invalid")
        return super().get_object(**kwargs)

    def put_object(self, *, Key, **kwargs):
        if self.fail_put == "lost" or (self.fail_put == "landed" and Key == MANIFEST_KEY):
            if self.fail_put == "landed":
                super().put_object(Key=Key, **kwargs)
            raise ReadTimeoutError(endpoint_url="https://test.invalid")
        return super().put_object(Key=Key, **kwargs)


def _remote(path: Path, client: MemoryS3) -> R2PreparedFeedQueue:
    queue = R2PreparedFeedQueue(path, client=client, config=CONFIG)
    queue.read_retry_delays = ()
    return queue


@pytest.fixture
def approve(tmp_path, monkeypatch):
    """``approve(studio_id, index)`` runs the real on_approve callback for one package."""
    passed = type("Facts", (), {"passed": True, "errors": ()})()
    monkeypatch.setattr(studio_cli, "check_caption_facts", lambda manifest: passed)
    monkeypatch.setattr("src.publish_gate.approval_blockers", lambda manifest: [])
    client = FlakyS3()
    on_approve = studio_cli.build_studio_on_approve(
        tmp_path / "queue", use_r2=True, r2_queue_factory=lambda path: _remote(path, client),
        protected_ids=lambda: run.protected())

    def run(studio_id: str, index: int, **manifest) -> None:
        slides = tmp_path / studio_id / "slides"
        slides.mkdir(parents=True, exist_ok=True)
        names = [f"slide-{n}.jpg" for n in range(6)]
        for name in names:
            Image.new("RGB", (1080, 1350), "navy").save(slides / name)
        artworks = [{"id": f"aic_{index}-{n}", "title": f"Work {n}", "artist": "Known artist", "license": "CC0-1.0",
                     "is_public_domain": True, "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "source": "aic"}
                    for n in range(5)]
        on_approve({"id": studio_id, "publish_gate": {"passed": True}, "slides": names, "artworks": artworks,
                    "caption": "Museum art credits", **manifest}, tmp_path / studio_id)

    run.client, run.local = client, PreparedFeedQueue(tmp_path / "queue")
    run.protected = set
    return run


def _by_studio(queue: PreparedFeedQueue) -> dict[str, tuple[str, str | None]]:
    return {p["content"]["publication_metadata"]["studio_package_id"]: (p["state"], p.get("reason"))
            for p in queue._load()["packages"]}


# ---------------------------------------------------------------- approval rollback

def test_lost_r2_write_frees_the_works_for_the_next_attempt(approve):
    """2026-12-18: the leftover READY entry refused every later package of the same spec."""
    approve.client.fail_put = "lost"
    with pytest.raises(StudioError, match="Queue approval sync failed") as error:
        approve("pkg-1", 1)
    assert error.value.status == 422
    assert _by_studio(approve.local) == {"pkg-1": ("QUARANTINED", WITHDRAWN_REASON)}
    approve.client.fail_put = None
    approve("pkg-2", 1)  # same works, rebuilt package
    assert _by_studio(approve.local)["pkg-2"] == ("READY", None)


def test_write_that_landed_despite_the_error_is_an_approval(approve, tmp_path):
    approve.client.fail_put = "landed"
    approve("pkg-1", 1)
    assert _by_studio(approve.local) == {"pkg-1": ("READY", None)}
    assert _by_studio(_remote(tmp_path / "check", approve.client)) == {"pkg-1": ("READY", None)}


def test_unreadable_r2_after_a_failed_write_still_fails_and_frees_the_works(approve):
    approve("pkg-0", 9)
    approve.client.fail_put, put = "lost", approve.client.put_object

    def put_then_go_dark(**kwargs):
        approve.client.fail_reads = True
        return put(**kwargs)

    approve.client.put_object = put_then_go_dark
    with pytest.raises(StudioError, match="write outcome is uncertain"):
        approve("pkg-1", 1)
    assert _by_studio(approve.local)["pkg-1"] == ("QUARANTINED", WITHDRAWN_REASON)
    assert _by_studio(approve.local)["pkg-0"] == ("READY", None)


# ---------------------------------------------------------------- reconcile

def _queues(tmp_path: Path, *studio_ids: str) -> tuple[PreparedFeedQueue, MemoryS3, dict[str, str]]:
    local = PreparedFeedQueue(tmp_path / "queue")
    ids = {studio_id: local.enqueue_package(_approved(tmp_path, studio_id, n, studio_id), now=NOW)
           for n, studio_id in enumerate(studio_ids, start=1)}
    return local, MemoryS3(), ids


def test_leftover_of_a_rejected_or_unfinished_package_is_released(tmp_path):
    local, client, ids = _queues(tmp_path, "rejected", "draft", "gone", "approved", "queued")
    remote = _remote(tmp_path / "r2", client)
    remote.enqueue_package(local, ids["queued"], now=NOW)
    status = {"rejected": "rejected", "draft": "draft", "approved": "approved", "queued": "approved"}

    result = reconcile_local_queue(local, remote, studio_status=status.get, now=LATER)

    assert sorted(result["released"]) == ["draft", "gone", "rejected"]
    assert result["approved_not_in_r2"] == ["approved"]  # named, never dropped
    states = _states(local)
    assert {states[ids[k]] for k in ("rejected", "draft", "gone")} == {("QUARANTINED", WITHDRAWN_REASON)}
    assert states[ids["approved"]] == states[ids["queued"]] == ("READY", None)
    before = local.manifest.read_bytes()
    assert reconcile_local_queue(local, remote, studio_status=status.get, now=LATER)["released"] == []
    assert local.manifest.read_bytes() == before


def test_an_approval_in_progress_is_left_alone(tmp_path):
    """Studio writes local first and R2 up to minutes later; its manifest still says draft."""
    local, client, ids = _queues(tmp_path, "draft")
    result = reconcile_local_queue(local, _remote(tmp_path / "r2", client), studio_status=lambda _: "draft",
                                   now=NOW + timedelta(minutes=5))
    assert result["released"] == [] and _states(local)[ids["draft"]] == ("READY", None)


def test_published_and_dropped_packages_are_mirrored_so_the_queue_never_fills_up(tmp_path):
    local, client, ids = _queues(tmp_path, "published", "lost", "waiting")
    remote = _remote(tmp_path / "r2", client)
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=NOW)
    for owner, successful in (("run:1", True), ("run:2", False)):
        claim = remote.claim_approved_or_fallback(protected_ids=set(), owner=owner, now=NOW)
        remote.finish(claim.package_id, owner=owner, successful=successful)

    result = reconcile_local_queue(local, remote, studio_status=lambda _: "approved", now=LATER)

    assert result["mirrored"] == 2 and result["released"] == [] and result["approved_not_in_r2"] == []
    assert _states(local) == {ids["published"]: ("CONSUMED", "confirmed_publication"),
                              ids["lost"]: ("QUARANTINED", "unverified_outcome"),
                              ids["waiting"]: ("READY", None)}


def test_full_local_queue_accepts_approvals_again_after_the_mirror(tmp_path, monkeypatch):
    monkeypatch.setattr("src.feed_queue.MAX_MANIFEST_PACKAGES", 2)
    assert MAX_MANIFEST_PACKAGES == 120
    local, client, ids = _queues(tmp_path, "a", "b")
    remote = _remote(tmp_path / "r2", client)
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=NOW)
    with pytest.raises(ValueError, match="capacity"):
        local.enqueue_package(_approved(tmp_path, "c", 3, "c"), now=NOW)
    claim = remote.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=NOW)
    remote.finish(claim.package_id, owner="run:1", successful=True)
    reconcile_local_queue(local, remote, studio_status=lambda _: "approved", now=LATER)
    local.enqueue_package(_approved(tmp_path, "c", 3, "c"), now=NOW)


def test_package_studio_rejected_is_withdrawn_from_r2_after_an_hour(tmp_path):
    local, client, ids = _queues(tmp_path, "rejected", "kept")
    remote = _remote(tmp_path / "r2", client)
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=NOW)
    status = {"rejected": "rejected", "kept": "approved"}

    early = reconcile_local_queue(local, remote, studio_status=status.get, now=NOW + timedelta(minutes=5))
    assert early["withdrawn_from_r2"] == []  # a re-approval in Studio may be in progress
    result = reconcile_local_queue(local, remote, studio_status=status.get, now=LATER)

    assert result["withdrawn_from_r2"] == ["rejected"]
    claim = remote.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=LATER)
    assert claim.package_id == ids["kept"]
    assert remote.claim_approved_or_fallback(protected_ids=set(), owner="run:2", now=LATER) is None


def test_unreadable_r2_changes_nothing(tmp_path):
    local, _, _ = _queues(tmp_path, "rejected")
    client = FlakyS3()
    client.fail_reads = True
    before = local.manifest.read_bytes()
    with pytest.raises(RuntimeError):
        reconcile_local_queue(local, _remote(tmp_path / "r2", client), studio_status=lambda _: "rejected", now=LATER)
    assert local.manifest.read_bytes() == before


def test_missing_local_queue_is_not_created(tmp_path):
    local = PreparedFeedQueue(tmp_path / "queue")
    result = reconcile_local_queue(local, _remote(tmp_path / "r2", MemoryS3()), studio_status=lambda _: None, now=LATER)
    assert result == {"mirrored": 0, "released": [], "approved_not_in_r2": [], "dropped_in_r2": [],
                      "withdrawn_from_r2": []}
    assert not local.manifest.exists()


def test_autopilot_callback_reads_the_status_from_studio(tmp_path):
    from scripts.autopilot import _queue_sync

    class Service:
        def load_manifest(self, package_id):
            if package_id == "gone":
                raise StudioError(404, "Package not found")
            if package_id == "damaged":
                raise ValueError("Expecting value")
            return {"status": package_id}

    local, client, ids = _queues(tmp_path, "rejected", "gone", "damaged", "approved")
    result = _queue_sync(_remote(tmp_path / "r2", client), Service(), local.directory)()  # real clock: all settled
    assert sorted(result["released"]) == ["gone", "rejected"]
    assert sorted(result["approved_not_in_r2"]) == ["approved", "damaged"]
    assert _states(local)[ids["damaged"]] == ("READY", None)


# ---------------------------------------------------------------- review findings, 2026-12-19

@pytest.mark.parametrize("status", ["rejected", "draft"])
def test_rolled_back_package_that_landed_late_is_withdrawn_at_once(tmp_path, status):
    """The withdrawn local entry proves the rollback: no hour of waiting, whatever Studio says."""
    local, client, ids = _queues(tmp_path, "late")
    remote = _remote(tmp_path / "r2", client)
    remote.enqueue_package(local, ids["late"], now=NOW)
    local.withdraw("late", now=NOW)
    result = reconcile_local_queue(local, remote, studio_status=lambda _: status, now=NOW + timedelta(minutes=5))
    assert result["withdrawn_from_r2"] == ["late"]
    assert _states(remote)[ids["late"]] == ("QUARANTINED", WITHDRAWN_REASON)


def test_failed_withdrawal_keeps_the_rest_of_the_result(tmp_path):
    local, _, ids = _queues(tmp_path, "left", "first", "second")
    client = FlakyS3()
    remote = _remote(tmp_path / "r2", client)
    for name in ("first", "second"):
        remote.enqueue_package(local, ids[name], now=NOW)
        local.withdraw(name, now=NOW)
    withdraw, calls = remote.withdraw, []

    def flaky(queue_id, **kwargs):
        calls.append(queue_id)
        if queue_id == ids["first"]:
            raise RuntimeError("Prepared R2 write outcome is uncertain; do not retry")
        return withdraw(queue_id, **kwargs)

    remote.withdraw = flaky
    result = reconcile_local_queue(local, remote, studio_status=lambda _: "rejected", now=LATER)
    assert calls == [ids["first"], ids["second"]]
    assert result["released"] == ["left"] and result["withdrawn_from_r2"] == ["second"]
    assert result["error"] == "RuntimeError"


def test_packages_the_publisher_dropped_are_named(tmp_path):
    local, client, ids = _queues(tmp_path, "met", "pulled", "owner", "published")
    remote = _remote(tmp_path / "r2", client)
    for queue_id in ids.values():
        remote.enqueue_package(local, queue_id, now=NOW)
    for name in ("pulled", "owner"):
        remote.withdraw(name, now=NOW)
    claim = remote.claim_approved_or_fallback(protected_ids={"aic_1-0"}, owner="run:1", now=NOW)
    remote.finish(claim.package_id, owner="run:1", successful=True)
    status = {"met": "approved", "pulled": "approved", "owner": "rejected", "published": "approved"}

    result = reconcile_local_queue(local, remote, studio_status=status.get, now=LATER)

    assert result["mirrored"] == 4
    # "pulled": the withdrawal was stored but Studio never heard, so it still shows the package as approved.
    assert sorted(result["dropped_in_r2"]) == ["met: protected_artwork", "pulled: withdrawn"]


def test_works_published_before_are_refused_at_approval_with_the_reason(approve, tmp_path):
    """The publisher would drop the package silently; the mirror must not hide that from the owner."""
    from src.autopilot import is_infra_failure

    approve("pkg-1", 1)
    remote = _remote(tmp_path / "runner", approve.client)
    claim = remote.claim_approved_or_fallback(protected_ids=set(), owner="run:1")
    remote.finish(claim.package_id, owner="run:1", successful=True)
    reconcile_local_queue(approve.local, remote, studio_status=lambda _: "approved")
    approve.protected = lambda: set(claim.content.publication_ids)  # publication history
    with pytest.raises(StudioError, match="publisher blocks.*aic_1-0") as error:
        approve("pkg-2", 1)
    assert not is_infra_failure(error.value)  # the spec is skipped and reported, not retried forever
    approve("pkg-3", 2)
