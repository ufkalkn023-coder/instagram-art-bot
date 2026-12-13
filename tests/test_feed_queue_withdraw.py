"""Withdrawing an approved package from the feed queues (local and R2) and from the Studio."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.studio import build_studio_on_withdraw
from src.carousel_studio_server import CarouselStudioService, StudioError
from src.feed_queue import PreparedFeedQueue, QueueWithdrawRefused, WITHDRAWN_REASON
from src.publication_state import StateConfiguration
from src.r2_feed_queue import R2PreparedFeedQueue
from tests.test_carousel_studio_server import _make_stub_generator
from tests.test_feed_queue import NOW, content
from tests.test_r2_feed_queue import MemoryS3

CONFIG = StateConfiguration("account", "private-state", "key", "secret")


def _approved(tmp_path: Path, name: str, index: int, studio_id: str):
    directory = tmp_path / name
    directory.mkdir(parents=True, exist_ok=True)
    prepared = content(directory, "carousel", index)
    prepared.publication_metadata["approval_status"] = "approved"
    prepared.publication_metadata["studio_package_id"] = studio_id
    return prepared


def _local_with_two(tmp_path: Path) -> tuple[PreparedFeedQueue, str, str]:
    queue = PreparedFeedQueue(tmp_path / "queue")
    first = queue.enqueue_package(_approved(tmp_path, "a", 1, "studio-a"), now=NOW)
    second = queue.enqueue_package(_approved(tmp_path, "b", 2, "studio-b"), now=NOW)
    return queue, first, second


def _remote(tmp_path: Path, client: MemoryS3, name: str = "runner") -> R2PreparedFeedQueue:
    return R2PreparedFeedQueue(tmp_path / name, client=client, config=CONFIG)


def _states(queue: PreparedFeedQueue) -> dict[str, tuple[str, str | None]]:
    return {item["id"]: (item["state"], item["reason"]) for item in queue.status()}


# ---------------------------------------------------------------- local queue

def test_withdraw_by_studio_id_quarantines_ready_package_and_it_is_never_claimed(tmp_path):
    queue, first, second = _local_with_two(tmp_path)
    result = queue.withdraw("studio-a", now=NOW)
    assert result == {"withdrawn": [first], "already_withdrawn": []}
    assert _states(queue)[first] == ("QUARANTINED", WITHDRAWN_REASON)
    assert _states(queue)[second] == ("READY", None)
    claim = queue.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=NOW)
    assert claim.package_id == second
    assert queue.claim_approved_or_fallback(protected_ids=set(), owner="run:2", now=NOW) is None


def test_withdraw_by_queue_id_and_repeat_is_a_no_op(tmp_path):
    queue, first, _ = _local_with_two(tmp_path)
    assert queue.withdraw(first, now=NOW)["withdrawn"] == [first]
    before = queue.manifest.read_bytes()
    assert queue.withdraw(first, now=NOW) == {"withdrawn": [], "already_withdrawn": [first]}
    assert queue.manifest.read_bytes() == before


def test_withdraw_unknown_id_is_a_no_op_even_without_a_manifest(tmp_path):
    empty = PreparedFeedQueue(tmp_path / "empty")
    assert empty.withdraw("studio-x", now=NOW) == {"withdrawn": [], "already_withdrawn": []}
    assert not empty.manifest.exists()
    queue, _, _ = _local_with_two(tmp_path)
    before = queue.manifest.read_bytes()
    assert queue.withdraw("studio-x", now=NOW) == {"withdrawn": [], "already_withdrawn": []}
    assert queue.manifest.read_bytes() == before


@pytest.mark.parametrize("successful", [None, True, False])
def test_withdraw_refuses_claimed_published_or_uncertain_package(tmp_path, successful):
    queue, first, _ = _local_with_two(tmp_path)
    claim = queue.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=NOW)
    assert claim.package_id == first
    if successful is not None:  # True: CONSUMED; False: QUARANTINED unverified_outcome
        queue.finish(first, owner="run:1", successful=successful)
    before = queue.manifest.read_bytes()
    with pytest.raises(QueueWithdrawRefused, match="already claimed or published"):
        queue.withdraw("studio-a", now=NOW)
    assert queue.manifest.read_bytes() == before


def test_withdraw_requires_an_id(tmp_path):
    with pytest.raises(ValueError):
        PreparedFeedQueue(tmp_path / "queue").withdraw("  ", now=NOW)


# ---------------------------------------------------------------- R2 queue

def test_r2_withdraw_uses_etag_guarded_write_and_fresh_runner_cannot_claim(tmp_path):
    local, first, second = _local_with_two(tmp_path)
    client = MemoryS3()
    remote = _remote(tmp_path, client)
    remote.enqueue_package(local, first, now=NOW)
    remote.enqueue_package(local, second, now=NOW)
    writes_before = len(client.writes)

    assert remote.withdraw("studio-a", now=NOW) == {"withdrawn": [first], "already_withdrawn": []}
    manifest_writes = [w for w in client.writes[writes_before:] if w[0].endswith("manifest.json")]
    assert len(manifest_writes) == 1 and manifest_writes[0][1] is not None  # IfMatch etag

    fresh = _remote(tmp_path, client, "fresh-runner")
    claim = fresh.claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=NOW)
    assert claim.package_id == second
    # A withdrawn entry is safe evidence: it does not block early stock planning.
    assert fresh.stock_status(now=NOW)["reason"] != "QUARANTINED_PRESENT"


def test_r2_withdraw_unknown_id_writes_nothing(tmp_path):
    local, first, _ = _local_with_two(tmp_path)
    client = MemoryS3()
    remote = _remote(tmp_path, client)
    remote.enqueue_package(local, first, now=NOW)
    writes_before = len(client.writes)
    assert remote.withdraw("studio-x", now=NOW) == {"withdrawn": [], "already_withdrawn": []}
    assert len(client.writes) == writes_before
    empty = _remote(tmp_path, MemoryS3(), "empty")
    assert empty.withdraw("studio-x", now=NOW) == {"withdrawn": [], "already_withdrawn": []}


def test_r2_withdraw_refuses_claimed_package(tmp_path):
    local, first, _ = _local_with_two(tmp_path)
    client = MemoryS3()
    remote = _remote(tmp_path, client)
    remote.enqueue_package(local, first, now=NOW)
    assert _remote(tmp_path, client, "publisher").claim_approved_or_fallback(
        protected_ids=set(), owner="run:1", now=NOW).package_id == first
    writes_before = len(client.writes)
    with pytest.raises(QueueWithdrawRefused):
        remote.withdraw("studio-a", now=NOW)
    assert len(client.writes) == writes_before


def test_r2_withdraw_loses_cas_race_without_overwriting(tmp_path):
    local, first, _ = _local_with_two(tmp_path)
    client = MemoryS3()
    remote = _remote(tmp_path, client)
    remote.enqueue_package(local, first, now=NOW)
    key = remote.manifest_key
    client.before_put = lambda: client.objects.__setitem__(key, client.objects[key] + b" ")
    with pytest.raises(RuntimeError, match="ownership conflict"):
        remote.withdraw("studio-a", now=NOW)


# ---------------------------------------------------------------- Studio

def _studio(tmp_path: Path, on_withdraw) -> tuple[CarouselStudioService, str, Path]:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator, on_withdraw=on_withdraw)
    draft, = service.generate_drafts()
    manifest_path = tmp_path / "studio" / "packages" / draft["id"] / "manifest.json"
    return service, draft["id"], manifest_path


def _mark_approved(manifest_path: Path) -> None:
    manifest = json.loads(manifest_path.read_text())
    manifest.update(status="approved", sync_ready=True)
    manifest_path.write_text(json.dumps(manifest))


def test_studio_reject_of_draft_does_not_touch_the_queue(tmp_path):
    calls = []
    service, pkg, _ = _studio(tmp_path, lambda m: calls.append(m["id"]) or {})
    result = service.reject_package(pkg, replace=False)
    assert result["rejected"]["status"] == "rejected"
    assert calls == []
    assert "queue_withdrawal" not in result["rejected"]


def test_studio_reject_of_approved_package_withdraws_first(tmp_path):
    calls = []

    def on_withdraw(manifest):
        calls.append((manifest["id"], manifest["status"]))
        return {"local": {"withdrawn": ["q-1"], "already_withdrawn": []}}

    service, pkg, manifest_path = _studio(tmp_path, on_withdraw)
    _mark_approved(manifest_path)
    result = service.reject_package(pkg, replace=False)
    assert calls == [(pkg, "approved")]
    stored = json.loads(manifest_path.read_text())
    assert stored["status"] == "rejected" and stored["sync_ready"] is False
    assert stored["queue_withdrawal"]["local"]["withdrawn"] == ["q-1"]
    assert result["rejected"]["status"] == "rejected"


@pytest.mark.parametrize("status", [409, 503])
def test_studio_withdraw_failure_leaves_package_approved(tmp_path, status):
    def on_withdraw(manifest):
        raise StudioError(status, "Queue withdrawal refused: already claimed")

    service, pkg, manifest_path = _studio(tmp_path, on_withdraw)
    _mark_approved(manifest_path)
    before = manifest_path.read_bytes()
    with pytest.raises(StudioError) as error:
        service.reject_package(pkg, replace=False)
    assert error.value.status == status
    assert manifest_path.read_bytes() == before
    assert json.loads(before)["status"] == "approved"


def test_studio_reject_of_approved_package_needs_a_withdraw_callback(tmp_path):
    service, pkg, manifest_path = _studio(tmp_path, None)
    _mark_approved(manifest_path)
    with pytest.raises(StudioError) as error:
        service.reject_package(pkg, replace=False)
    assert error.value.status == 409
    assert json.loads(manifest_path.read_text())["status"] == "approved"


def test_build_studio_on_withdraw_covers_r2_then_local_and_maps_refusal(tmp_path):
    queue_dir = tmp_path / "queue"
    local = PreparedFeedQueue(queue_dir)
    first = local.enqueue_package(_approved(tmp_path, "a", 1, "studio-a"), now=NOW)
    client = MemoryS3()
    factory = lambda path: R2PreparedFeedQueue(path, client=client, config=CONFIG)  # noqa: E731
    factory(queue_dir / ".r2-sync").enqueue_package(local, first, now=NOW)

    on_withdraw = build_studio_on_withdraw(queue_dir, use_r2=True, r2_queue_factory=factory)
    record = on_withdraw({"id": "studio-a"})
    assert record["r2"]["withdrawn"] == [first] and record["local"]["withdrawn"] == [first]
    assert factory(tmp_path / "check").claim_approved_or_fallback(protected_ids=set(), owner="r", now=NOW) is None
    assert on_withdraw({"id": "studio-a"})["r2"]["already_withdrawn"] == [first]

    second = local.enqueue_package(_approved(tmp_path, "b", 2, "studio-b"), now=NOW)
    factory(queue_dir / ".r2-sync").enqueue_package(local, second, now=NOW)
    factory(tmp_path / "publisher").claim_approved_or_fallback(protected_ids=set(), owner="run:1", now=NOW)
    with pytest.raises(StudioError) as error:
        on_withdraw({"id": "studio-b"})
    assert error.value.status == 409
    # R2 refused, so the local copy was not touched either.
    assert _states(local)[second] == ("READY", None)
