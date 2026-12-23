"""``manage_feed_schedule.py close-unpublished``: the way out when a locked post turns out not to be live."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests
from botocore.exceptions import EndpointConnectionError

from scripts import manage_feed_schedule
from src import history_tracker, instagram_poster, publication_reconciliation, publication_state, r2_media
from src.production_config import ProductionConfigurationError
from tests.test_feed_schedule import NOW, SHA, auth, ids, manager, reserve, setup_runtime
from tests.test_instagram_poster import FakeResponse
from tests.test_manage_feed_schedule import GitHub
from tests.test_publication_state import safety_candidate, store_for
from tests.test_reel_publication_lifecycle import _history

LATER = NOW + timedelta(days=1)
# The post of the receipt in the fixture ledger: an older one of ours, so the list is the right one.
OLD = {"id": "18112869197091685", "media_type": "CAROUSEL_ALBUM", "timestamp": "2026-10-02T17:17:00+0000"}


def post(media_id="999", kind="CAROUSEL_ALBUM", timestamp="2026-10-04T17:18:00+0000"):
    return {"id": media_id, "media_type": kind, "timestamp": timestamp}


@pytest.fixture
def locked(monkeypatch):
    """A paused Feed with one AMBIGUOUS publication that Meta knows nothing about."""
    store, client = setup_runtime(monkeypatch)
    publication_id = reserve()
    artwork_ids = ids(store)
    history_tracker.start_publication_attempt(
        artwork_ids, "parent", expected_publication_id=publication_id, authorization=auth())
    history_tracker.mark_artworks_ambiguous(artwork_ids, expected_publication_id=publication_id)
    manager(store).record_outcome(auth(), now=NOW)
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "123456")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "fixture-token")
    state = SimpleNamespace(store=store, client=client, publication_id=publication_id, artwork_ids=artwork_ids,
                            container=FakeResponse(200, {"status_code": "FINISHED"}),
                            media=FakeResponse(200, {"data": [OLD]}), cleaned=[], cleanup_complete=True)

    def get(url, **_):
        answer = state.media if url.endswith("/123456/media") else state.container
        if isinstance(answer, Exception):
            raise answer
        return answer

    def no_post(*_, **__):
        raise AssertionError("closing a publication must never write to Meta")

    monkeypatch.setattr(instagram_poster.requests, "get", get)
    monkeypatch.setattr(instagram_poster.requests, "post", no_post)
    monkeypatch.setattr(instagram_poster.time, "sleep", lambda _: None)
    monkeypatch.setattr(r2_media, "cleanup_publication_media", lambda publication_id, *, reason: (
        state.cleaned.append(publication_id) or SimpleNamespace(complete=state.cleanup_complete, deleted=0)))
    state.generation = lambda: store.load_safety()[0].generation
    state.rows = lambda: [row for row in store.load_safety()[0].active_publication_state.posted_artworks
                          if row["publication_id"] == publication_id]

    def close(*extra, now=LATER, **changes):
        options = {"--publication-id": publication_id, "--expected-generation": str(state.generation()),
                   "--evidence-ref": "profile checked 2026-10-05, no post"} | changes
        return manage_feed_schedule.main(
            ["close-unpublished", *(part for pair in options.items() for part in pair), *extra],
            manager=manager(store), github=GitHub(), now=now)

    state.close = close
    return state


def acknowledge(locked):
    manager(locked.store).acknowledge(expected_generation=locked.generation(), evidence_ref="operator:checked",
                                      audit_runs=GitHub().audit_runs, now=LATER)


def enable(locked):
    manager(locked.store).enable_continuous(expected_generation=locked.generation(), approved_sha=SHA, main_sha=SHA,
                                            review_ref="operator:checked", now=LATER)


def test_without_the_command_the_feed_cannot_be_reopened(locked):
    for step in (acknowledge, enable):
        with pytest.raises(ProductionConfigurationError, match="unresolved_ambiguous"):
            step(locked)
    with pytest.raises(ValueError, match="must be PUBLISHED"):
        publication_reconciliation.recover_publication_media_id(
            publication_id=locked.publication_id, media_id="999", access_token="t", now=LATER)


def test_the_default_is_a_dry_run(locked, capsys):
    puts = locked.client.puts
    assert locked.close() == 0
    assert json.loads(capsys.readouterr().out) == {
        "applied": False, "container_status": "FINISHED", "publication_id": locked.publication_id,
        "safety_generation": locked.generation(), "works": 6}
    assert locked.client.puts == puts and locked.cleaned == []
    assert {row["status"] for row in locked.rows()} == {"AMBIGUOUS"}


@pytest.mark.parametrize("container", ["FINISHED", "ERROR", "EXPIRED"])
def test_closing_frees_the_works_and_reopens_the_feed(locked, capsys, container):
    locked.container = FakeResponse(200, {"status_code": container})
    assert set(locked.artwork_ids) <= history_tracker.get_posted_ids()
    assert locked.close("--apply") == 0
    assert json.loads(capsys.readouterr().out)["safety_generation"] == locked.generation()
    assert {(row["status"], row["expiration_reason"]) for row in locked.rows()} == {
        ("EXPIRED", "operator_confirmed_not_published:profile checked 2026-10-05, no post")}
    assert not set(locked.artwork_ids) & history_tracker.get_posted_ids()
    assert history_tracker.publication_outcome(locked.artwork_ids) == "not_published"  # settles the queue package
    assert locked.cleaned == [locked.publication_id]

    acknowledge(locked)
    enable(locked)
    after = LATER + timedelta(days=1)
    assert manager(locked.store).admit(auth(789, created_at=after), now=after)


@pytest.mark.parametrize("change,code", [
    ({"container": FakeResponse(200, {"status_code": "PUBLISHED"})}, "CLOSE_REFUSED_CONTAINER_IS_PUBLISHED"),
    ({"container": FakeResponse(200, {"status_code": "IN_PROGRESS"})}, "CLOSE_REFUSED_CONTAINER_IS_IN_PROGRESS"),
    ({"container": FakeResponse(200, {})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"container": FakeResponse(400, {"error": {"code": 100}})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"container": requests.Timeout()}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {"data": [post(), OLD]})}, "CLOSE_REFUSED_UNEXPLAINED_POSTS: 999"),
    ({"media": FakeResponse(200, {"data": [post(kind="IMAGE"), OLD]})}, "CLOSE_REFUSED_UNEXPLAINED_POSTS: 999"),
    ({"media": FakeResponse(200, {"data": [post(kind="NEW_KIND"), OLD]})}, "CLOSE_REFUSED_UNEXPLAINED_POSTS: 999"),
    ({"media": FakeResponse(200, {"data": [post(timestamp="2026-10-04T16:40:00+0000"), OLD]})},
     "CLOSE_REFUSED_UNEXPLAINED_POSTS: 999"),
    ({"media": FakeResponse(200, {"data": []})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {"data": [post(OLD["id"])]})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {"data": [OLD | {"id": "1"}]})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {"data": [post(timestamp="yesterday"), OLD]})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {"data": [{"id": "999"}, OLD]})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(200, {})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": FakeResponse(403, {"error": {"code": 10}})}, "CLOSE_META_ANSWER_UNREADABLE"),
    ({"media": requests.ConnectionError()}, "CLOSE_META_ANSWER_UNREADABLE"),
], ids=["published", "in_progress", "no_status", "container_refused", "container_timeout", "new_carousel", "new_image", "new_kind",
        "dated_by_its_container", "empty_list", "list_too_short", "foreign_list",
        "bad_timestamp", "row_incomplete", "no_list",
        "media_refused", "media_lost"])
def test_any_sign_of_a_live_post_or_an_unreadable_answer_refuses(locked, capsys, change, code):
    vars(locked).update(change)
    puts = locked.client.puts
    assert locked.close("--apply") == 1
    assert capsys.readouterr().err.strip() == f"SCHEDULE_CONTROL_FAILED: {code}"
    assert locked.client.puts == puts and locked.cleaned == []
    assert {row["status"] for row in locked.rows()} == {"AMBIGUOUS"}


def test_a_reel_posted_by_hand_does_not_refuse(locked):
    locked.media = FakeResponse(200, {"data": [post(kind="VIDEO"), OLD]})
    assert locked.close("--apply") == 0


def test_a_newer_post_with_a_receipt_is_explained():
    rows = [post("ours"), post("unknown"), OLD]
    assert publication_reconciliation._unexplained_posts(rows, NOW, {"ours", OLD["id"]}) == ["unknown"]


def test_only_an_ambiguous_attempt_with_a_container_can_be_closed(monkeypatch, capsys):
    """PUBLISHING may still belong to a running job; without a container Meta cannot be asked."""
    store, client = setup_runtime(monkeypatch)
    publication_id = reserve()
    command = ["close-unpublished", "--apply", "--publication-id", publication_id, "--evidence-ref", "looked"]

    def refused():
        puts = client.puts
        generation = str(store.load_safety()[0].generation)
        assert manage_feed_schedule.main([*command, "--expected-generation", generation], manager=manager(store),
                                         github=GitHub(), now=LATER) == 1
        return "WITHOUT_A_MEDIA_ID" in capsys.readouterr().err and client.puts == puts

    assert refused()  # PENDING
    saved = {key: dict(value) for key, value in client.objects.items()}
    history_tracker.start_publication_attempt(ids(store), "parent", expected_publication_id=publication_id,
                                              authorization=auth())
    assert refused()  # PUBLISHING
    client.objects.update(saved)
    history_tracker.mark_artworks_ambiguous(ids(store), expected_publication_id=publication_id)
    assert refused()  # AMBIGUOUS, but the attempt never recorded a container


@pytest.mark.parametrize("changes,now,code", [
    ({"--expected-generation": "1"}, LATER, "Schedule expected generation changed"),
    ({"--evidence-ref": "  "}, LATER, "CLOSE_EVIDENCE_REQUIRED"),
    ({"--publication-id": "66a4cac3-3db7-419d-bb05-74bd16a68801"}, LATER,
     "CLOSE_REQUIRES_AN_AMBIGUOUS_PUBLICATION_WITHOUT_A_MEDIA_ID"),
    ({}, NOW + timedelta(minutes=49), "CLOSE_ATTEMPT_TOO_RECENT"),
], ids=["generation", "evidence", "other_publication", "too_recent"])
def test_the_operator_must_name_the_state_the_evidence_and_the_publication(locked, capsys, changes, now, code):
    puts = locked.client.puts
    assert locked.close("--apply", now=now, **changes) == 1
    assert capsys.readouterr().err.strip() == f"SCHEDULE_CONTROL_FAILED: {code}"
    assert locked.client.puts == puts


def test_a_recorded_media_id_can_never_be_closed(locked, capsys):
    history_tracker.record_publish_response(locked.artwork_ids, "media-1",
                                            expected_publication_id=locked.publication_id)
    assert locked.close("--apply") == 1
    assert "WITHOUT_A_MEDIA_ID" in capsys.readouterr().err
    with pytest.raises(publication_state.StateValidationError, match="cannot expire"):  # the store refuses too
        history_tracker.mark_publication_not_published(
            locked.artwork_ids, f"{publication_state.OPERATOR_NOT_PUBLISHED}:x", authoritative=True,
            expected_publication_id=locked.publication_id)


def test_only_the_operator_reason_opens_the_lock(locked):
    for reason in ("definitive_media_publish_rejection:x", publication_state.OPERATOR_NOT_PUBLISHED):
        with pytest.raises(publication_state.StateValidationError, match="cannot move backward"):
            history_tracker.mark_publication_not_published(
                locked.artwork_ids, reason, authoritative=True, expected_publication_id=locked.publication_id)


@pytest.mark.parametrize("status", ["PUBLISHED", "PUBLISHING", "PENDING", "EXPIRED"])
def test_the_store_exception_covers_no_other_status(status):
    new = {"status": "EXPIRED", "expiration_reason": f"{publication_state.OPERATOR_NOT_PUBLISHED}:looked"}
    assert publication_state._closed_by_operator({"status": "AMBIGUOUS"}, new)
    assert not publication_state._closed_by_operator({"status": status}, new)
    assert not publication_state._closed_by_operator({"status": "AMBIGUOUS"}, new | {"status": "PENDING"})


def test_the_store_exception_does_not_open_a_reel_lock():
    raw = safety_candidate()
    reel = _history(status="AMBIGUOUS", staged=True)["reel_reservations"][0]
    raw["active_publication_state"]["reel_reservations"] = [reel]
    store, client = store_for(publication_state.seal(raw))
    state, etag = store.load_safety()
    value = state.model_dump(mode="json")
    value["generation"] += 1
    row = value["active_publication_state"]["reel_reservations"][0]
    row.update(status="EXPIRED", ambiguous_at=None, ambiguity_reason=None, expired_at="2026-10-05T00:00:00Z",
               expiration_reason=f"{publication_state.OPERATOR_NOT_PUBLISHED}:looked")
    with pytest.raises(publication_state.StateValidationError, match="Live Reel lock cannot move backward"):
        store.update_safety(publication_state.seal(value), etag)


def test_a_close_whose_write_answer_was_lost_can_be_finished(locked, capsys, monkeypatch):
    """The steps the guide gives for StateWriteUncertainError."""
    put = locked.client.put_object

    def landed_but_unanswered(**arguments):
        put(**arguments)
        raise EndpointConnectionError(endpoint_url="https://fake.example")

    with monkeypatch.context() as lost:
        lost.setattr(locked.client, "put_object", landed_but_unanswered)
        assert locked.close("--apply") == 1
    assert "StateWriteUncertainError" in capsys.readouterr().err
    assert locked.close() == 1 and "CLOSE_REQUIRES_AN_AMBIGUOUS" in capsys.readouterr().err
    assert {row["status"] for row in locked.rows()} == {"EXPIRED"} and locked.cleaned == []
    assert publication_reconciliation.reconcile_publications(access_token="t", now=LATER).cleanup_failures == 0
    assert locked.cleaned == [locked.publication_id]
    acknowledge(locked)
    enable(locked)


def test_media_that_could_not_be_deleted_is_reported_and_retried(locked, capsys):
    locked.cleanup_complete = False
    assert locked.close("--apply") == 0
    assert json.loads(capsys.readouterr().out)["media_cleanup_complete"] is False
    with pytest.raises(ProductionConfigurationError, match="cleanup_queue_unresolved"):
        acknowledge(locked)
    locked.cleanup_complete = True
    assert publication_reconciliation.reconcile_publications(access_token="t", now=LATER).cleanup_failures == 0
    acknowledge(locked)
    enable(locked)
