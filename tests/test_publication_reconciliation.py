from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import main
from src import history_tracker, publication_reconciliation, r2_media
from tests.test_feed_schedule_runtime import PUBLISHED, SCHEDULED


NOW = datetime(2026, 8, 26, 12, 0, tzinfo=timezone.utc)


def _single(
    status="PUBLISHING",
    *,
    publication_id="single-1",
    artwork_id="aic_1",
    container_id="container-1",
    published_media_id=None,
    started_at="2026-08-26T10:00:00Z",
):
    record = {
        "id": artwork_id,
        "publication_id": publication_id,
        "publication_type": "SINGLE",
        "status": status,
        "reserved_at": "2026-08-26T09:00:00Z",
    }
    if container_id is not None:
        record["container_id"] = container_id
    if started_at is not None:
        record["publish_started_at"] = started_at
    if published_media_id is not None:
        record["publish_response_media_id"] = published_media_id
    return record


def _carousel(status="PUBLISHING", *, container_id="parent-1", featured_count=8):
    publication_id = "carousel-1"
    records = []
    for index in range(featured_count + 1):
        records.append(
            {
                "id": "met_cover" if index == 0 else f"aic_{index}",
                "publication_id": publication_id,
                "publication_type": "CAROUSEL",
                "publication_role": "COVER" if index == 0 else "FEATURED",
                "featured_position": index if index else None,
                "status": status,
                "reserved_at": "2026-08-26T09:00:00Z",
                "publish_started_at": "2026-08-26T10:00:00Z",
                "container_id": container_id,
                "child_container_ids": [
                    f"child-{child}" for child in range(featured_count + 1)
                ],
            }
        )
    return records


def _backend(monkeypatch, records):
    history = {"posted_artworks": records}
    uploads = []
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: (history, "etag"))
    monkeypatch.setattr(
        history_tracker,
        "_upload_history",
        lambda value, etag: uploads.append((value, etag)),
    )
    return history, uploads


def test_stale_pending_expires_without_instagram_lookup(monkeypatch):
    record = _single(
        "PENDING", container_id=None, started_at=None
    )
    _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("PENDING must not query Instagram"),
    )
    cleaned = []
    monkeypatch.setattr(
        publication_reconciliation.r2_media,
        "cleanup_publication_media",
        lambda publication_id, **kwargs: cleaned.append(publication_id)
        or r2_media.MediaCleanupSummary(
            publication_id, 1, 1, 0, True, kwargs["reason"]
        ),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert record["status"] == "EXPIRED"
    assert summary.confirmed_not_published == 1
    assert cleaned == ["single-1"]


@pytest.mark.parametrize("featured_count", [5, 6, 8])
def test_parent_published_status_without_media_identity_keeps_whole_carousel_ambiguous(
    monkeypatch, featured_count
):
    records = _carousel(featured_count=featured_count)
    _, uploads = _backend(monkeypatch, records)
    calls = []
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: calls.append((container_id, token)) or "PUBLISHED",
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert calls == [("parent-1", "token")]
    assert {record["status"] for record in records} == {"AMBIGUOUS"}
    assert len(uploads) == 1
    assert summary.still_ambiguous == 1


@pytest.mark.parametrize("featured_count", [5, 6, 8])
def test_carousel_boundary_persists_parent_and_children_on_every_row(
    monkeypatch, featured_count
):
    records = _carousel("PENDING", container_id=None, featured_count=featured_count)
    for record in records:
        record.pop("publish_started_at", None)
        record.pop("child_container_ids", None)
    _backend(monkeypatch, records)
    ids = [record["id"] for record in records]
    children = tuple(f"child-{index}" for index in range(featured_count + 1))

    assert history_tracker.start_publication_attempt(
        ids, "parent-1", children
    ) == featured_count + 1

    assert {record["status"] for record in records} == {"PUBLISHING"}
    assert {record["container_id"] for record in records} == {"parent-1"}
    assert {
        tuple(record["child_container_ids"]) for record in records
    } == {children}
    assert all(record["publish_started_at"] for record in records)


@pytest.mark.parametrize("featured_count", [5, 6, 8])
def test_child_finished_status_is_never_used_as_publication_evidence(
    monkeypatch, featured_count
):
    records = _carousel(featured_count=featured_count)
    _backend(monkeypatch, records)
    queried = []
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: queried.append(container_id) or "FINISHED",
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert queried == ["parent-1"]
    assert {record["status"] for record in records} == {"AMBIGUOUS"}
    assert summary.still_ambiguous == 1


@pytest.mark.parametrize("container_status", ["ERROR", "EXPIRED"])
def test_container_failure_after_publish_boundary_keeps_whole_unit_ambiguous(
    monkeypatch, container_status
):
    records = _carousel("AMBIGUOUS")
    _backend(monkeypatch, records)
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: container_status,
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert {record["status"] for record in records} == {"AMBIGUOUS"}
    assert {record["reconciliation_evidence"] for record in records} == {
        f"container_status:{container_status}"
    }
    assert summary.still_ambiguous == 1
    assert summary.confirmed_not_published == 0


def test_confirmed_not_published_cleans_only_after_expired_cas_persists(
    monkeypatch,
):
    record = _single("PENDING", container_id=None, started_at=None)
    history, uploads = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("PENDING must not query Instagram"),
    )
    cleanup_observations = []

    def cleanup(publication_id, **kwargs):
        cleanup_observations.append(
            (
                publication_id,
                record["status"],
                len(uploads),
                history[history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY][0][
                    "publication_id"
                ],
            )
        )
        return r2_media.MediaCleanupSummary(
            publication_id, 1, 1, 0, True, kwargs["reason"]
        )

    monkeypatch.setattr(
        publication_reconciliation.r2_media,
        "cleanup_publication_media",
        cleanup,
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert cleanup_observations == [("single-1", "EXPIRED", 1, "single-1")]
    assert history[history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY] == []
    assert summary.confirmed_not_published == 1
    assert summary.cleanup_deleted == 1
    assert summary.cleanup_failures == 0


def test_reconciliation_status_only_published_ambiguous_and_error_outcomes_retain_media(
    monkeypatch,
):
    records = [
        _single(
            publication_id="single-published",
            artwork_id="aic_published",
            container_id="published",
        ),
        _single(
            publication_id="single-ambiguous",
            artwork_id="aic_ambiguous",
            container_id="ambiguous",
        ),
        _single(
            publication_id="single-error",
            artwork_id="aic_error",
            container_id="error",
        ),
    ]
    _backend(monkeypatch, records)

    def status(container_id, token):
        if container_id == "published":
            return "PUBLISHED"
        if container_id == "ambiguous":
            return "IN_PROGRESS"
        raise OSError("network")

    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        status,
    )
    monkeypatch.setattr(
        publication_reconciliation.r2_media,
        "cleanup_publication_media",
        lambda *args, **kwargs: pytest.fail("non-expired media was cleaned"),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert records[0]["status"] == "AMBIGUOUS"
    assert records[1]["status"] == "AMBIGUOUS"
    assert records[2]["status"] == "PUBLISHING"
    assert summary.cleanup_inspected == 0


def test_failed_expired_history_cas_never_reaches_media_cleanup(monkeypatch):
    record = _single("PENDING", container_id=None, started_at=None)
    history = {"posted_artworks": [record]}
    monkeypatch.setattr(
        history_tracker, "load_history_with_etag", lambda: (history, "etag")
    )
    monkeypatch.setattr(
        history_tracker,
        "_upload_history",
        lambda *args: (_ for _ in ()).throw(OSError("CAS write failed")),
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("PENDING must not query Instagram"),
    )
    monkeypatch.setattr(
        publication_reconciliation.r2_media,
        "cleanup_publication_media",
        lambda *args, **kwargs: pytest.fail("cleanup ran before durable EXPIRED"),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert record["status"] == "PENDING"
    assert history.get(history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY, []) == []
    assert summary.errors == 1
    assert summary.cleanup_inspected == 0


def test_expired_cleanup_failure_is_retryable_without_reopening_lifecycle(
    monkeypatch,
):
    record = _single("EXPIRED")
    record["expired_at"] = "2026-08-26T11:00:00Z"
    history = {
        "posted_artworks": [record],
        history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY: [
            {
                "publication_id": "single-1",
                "eligible_at": "2026-08-26T11:00:00Z",
                "reason": "container_status:ERROR",
            }
        ],
    }
    monkeypatch.setattr(
        history_tracker, "load_history_with_etag", lambda: (history, "etag")
    )
    monkeypatch.setattr(history_tracker, "_upload_history", lambda *args: None)
    attempts = []

    def cleanup(publication_id, **kwargs):
        attempts.append(publication_id)
        complete = len(attempts) == 2
        return r2_media.MediaCleanupSummary(
            publication_id,
            1,
            1 if complete else 0,
            0 if complete else 1,
            complete,
            kwargs["reason"],
        )

    monkeypatch.setattr(
        publication_reconciliation.r2_media,
        "cleanup_publication_media",
        cleanup,
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("EXPIRED cleanup queried Instagram"),
    )

    first = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )
    assert record["status"] == "EXPIRED"
    assert first.cleanup_failures == 1
    assert history[history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY]

    second = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )
    assert record["status"] == "EXPIRED"
    assert second.cleanup_failures == 0
    assert history[history_tracker.STAGING_MEDIA_CLEANUP_QUEUE_KEY] == []
    assert attempts == ["single-1", "single-1"]


def test_reconciliation_error_preserves_safe_state_and_scan_continues(monkeypatch):
    first = _single(publication_id="single-1", artwork_id="aic_1", container_id="bad")
    second = _single(publication_id="single-2", artwork_id="aic_2", container_id="good")
    _backend(monkeypatch, [first, second])

    def status(container_id, token):
        if container_id == "bad":
            raise OSError("network")
        return "PUBLISHED"

    monkeypatch.setattr(
        publication_reconciliation.instagram_poster, "get_container_status", status
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert first["status"] == "PUBLISHING"
    assert second["status"] == "AMBIGUOUS"
    assert summary.errors == 1
    assert summary.still_ambiguous == 1


def test_inconsistent_carousel_container_metadata_is_not_reconciled(monkeypatch):
    records = _carousel()
    records[-1]["container_id"] = "different-parent"
    _backend(monkeypatch, records)
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("inconsistent publication must not query Instagram"),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert {record["status"] for record in records} == {"PUBLISHING"}
    assert summary.errors == 1


def test_durable_publish_response_confirms_without_network_call(monkeypatch):
    record = _single(published_media_id="media-1")
    history, uploads = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("durable media response is already authoritative"),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert record["status"] == "PUBLISHED"
    assert record["media_id"] == "media-1"
    assert history["publications"][0]["media_id"] == "media-1"
    assert history["publications"][0]["artwork_ids"] == ["aic_1"]
    assert history["grid_publication_count"] == 1
    assert len(uploads) == 1
    assert summary.confirmed_published == 1


def test_published_container_without_media_identity_stays_ambiguous(monkeypatch):
    reconciled = _single()
    assert "media_id" not in reconciled
    assert "publish_response_media_id" not in reconciled
    history, _ = _backend(monkeypatch, [reconciled])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: "PUBLISHED",
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "_publish_container",
        lambda *args: pytest.fail("reconciliation must not call media_publish"),
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert reconciled["status"] == "AMBIGUOUS"
    assert "media_id" not in reconciled
    assert "publish_response_media_id" not in reconciled
    assert history.get("publications", []) == []
    assert history_tracker.get_posted_ids() == {"aic_1"}
    assert summary.confirmed_published == 0
    assert summary.still_ambiguous == 1
    assert summary.results == (
        publication_reconciliation.PublicationReconciliationResult(
            publication_id="single-1",
            previous_status="PUBLISHING",
            outcome=publication_reconciliation.ReconciliationOutcome.STILL_AMBIGUOUS,
            evidence="container_status:PUBLISHED_media_identity_missing",
        ),
    )


def test_operator_media_id_recovery_finalizes_one_published_unresolved_publication(
    monkeypatch,
):
    record = _single("AMBIGUOUS")
    history, uploads = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: "PUBLISHED",
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_instagram_media_id",
        lambda media_id, token: media_id,
        raising=False,
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_instagram_permalink",
        lambda media_id, token: "https://www.instagram.com/p/recovered/",
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "_publish_container",
        lambda *args: pytest.fail("operator recovery must not call media_publish"),
    )

    result = publication_reconciliation.recover_publication_media_id(
        publication_id="single-1",
        media_id="media-recovered-1",
        access_token="token",
        now=NOW,
    )

    assert result.outcome is publication_reconciliation.ReconciliationOutcome.CONFIRMED_PUBLISHED
    assert result.evidence == "operator_supplied_media_id_verified"
    assert record["status"] == "PUBLISHED"
    assert record["media_id"] == "media-recovered-1"
    assert record["publish_response_media_id"] == "media-recovered-1"
    assert record["permalink"] == "https://www.instagram.com/p/recovered/"
    assert history["publications"] == [
        {
            "id": "single-1",
            "type": "single",
            "media_id": "media-recovered-1",
            "artwork_ids": ["aic_1"],
            "posted_at": record["posted_at"],
            "permalink": "https://www.instagram.com/p/recovered/",
        }
    ]
    assert history["grid_publication_count"] == 1
    assert len(uploads) == 2


@pytest.mark.parametrize(
    ("container_status", "identity_result"),
    [
        ("PUBLISHED", OSError("media ID is unreadable")),
        ("PUBLISHED", "different-media-id"),
        ("ERROR", None),
    ],
    ids=("unreadable_media_id", "mismatched_media_id", "container_not_published"),
)
def test_operator_media_id_recovery_rejects_unverified_identity_without_mutating_history(
    monkeypatch, container_status, identity_result
):
    record = _single("AMBIGUOUS")
    history, uploads = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: container_status,
    )

    def read_media_id(media_id, token):
        if isinstance(identity_result, Exception):
            raise identity_result
        if isinstance(identity_result, str):
            return identity_result
        pytest.fail("media ID lookup requires container status PUBLISHED")

    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_instagram_media_id",
        read_media_id,
        raising=False,
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "_publish_container",
        lambda *args: pytest.fail("operator recovery must not call media_publish"),
    )

    with pytest.raises(ValueError):
        publication_reconciliation.recover_publication_media_id(
            publication_id="single-1",
            media_id="media-recovered-1",
            access_token="token",
            now=NOW,
        )

    assert record["status"] == "AMBIGUOUS"
    assert "media_id" not in record
    assert "publish_response_media_id" not in record
    assert history.get("publications", []) == []
    assert history_tracker.get_posted_ids() == {"aic_1"}
    assert history.get("grid_publication_count") is None
    assert uploads == []


def test_operator_media_id_recovery_keeps_finalization_when_permalink_lookup_fails(
    monkeypatch,
):
    record = _single("AMBIGUOUS")
    history, _ = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: "PUBLISHED",
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_instagram_media_id",
        lambda media_id, token: media_id,
        raising=False,
    )
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_instagram_permalink",
        lambda media_id, token: (_ for _ in ()).throw(OSError("unavailable")),
    )

    publication_reconciliation.recover_publication_media_id(
        publication_id="single-1",
        media_id="media-recovered-1",
        access_token="token",
        now=NOW,
    )

    assert record["status"] == "PUBLISHED"
    assert history["publications"][0]["media_id"] == "media-recovered-1"
    assert "permalink" not in history["publications"][0]


def test_operator_media_id_recovery_requires_a_durable_container_id(monkeypatch):
    record = _single("AMBIGUOUS", container_id=" ")
    history, _ = _backend(monkeypatch, [record])
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("an empty durable container ID must not be queried"),
    )

    with pytest.raises(ValueError, match="durable container"):
        publication_reconciliation.recover_publication_media_id(
            publication_id="single-1",
            media_id="media-recovered-1",
            access_token="token",
            now=NOW,
        )

    assert record["status"] == "AMBIGUOUS"
    assert history.get("publications", []) == []


def test_operator_media_id_recovery_cli_runs_only_explicit_recovery(monkeypatch):
    monkeypatch.setattr(main, "validate_reconciliation_configuration", lambda: None)
    recovered = []
    monkeypatch.setattr(
        main.publication_reconciliation,
        "recover_publication_media_id",
        lambda **kwargs: recovered.append(kwargs)
        or publication_reconciliation.PublicationReconciliationResult(
            publication_id="single-1",
            previous_status="AMBIGUOUS",
            outcome=publication_reconciliation.ReconciliationOutcome.CONFIRMED_PUBLISHED,
            evidence="operator_supplied_media_id_verified",
        ),
        raising=False,
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("operator recovery must not claim or publish a package"),
    )

    assert main.main(
        [
            "--recover-publication-id",
            "single-1",
            "--recover-media-id",
            "media-recovered-1",
        ]
    ) == 0
    assert recovered == [
        {
            "publication_id": "single-1",
            "media_id": "media-recovered-1",
            "access_token": "",
        }
    ]


def test_publish_response_survives_final_confirmation_failure(monkeypatch):
    record = _single()
    history = {"posted_artworks": [record]}
    uploads = 0
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: (history, "etag"))

    def upload(value, etag):
        nonlocal uploads
        uploads += 1
        if uploads == 2:
            raise OSError("R2 confirmation failed")

    monkeypatch.setattr(history_tracker, "_upload_history", upload)

    assert history_tracker.record_publish_response(["aic_1"], "media-1") == 1
    with pytest.raises(OSError, match="confirmation failed"):
        history_tracker.confirm_artwork("aic_1", "media-1")

    assert record["status"] == "PUBLISHING"
    assert record["publish_response_media_id"] == "media-1"


def test_reconciliation_is_bounded_and_unrelated_ambiguous_art_stays_quarantined(monkeypatch):
    records = [
        _single(
            "AMBIGUOUS",
            publication_id=f"single-{index}",
            artwork_id=f"aic_{index}",
            container_id=f"container-{index}",
        )
        for index in range(6)
    ]
    _backend(monkeypatch, records)
    calls = []
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: calls.append(container_id) or "FINISHED",
    )

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW, limit=3
    )

    assert summary.inspected == 3
    assert len(calls) == 3
    assert history_tracker.get_posted_ids() == {f"aic_{index}" for index in range(6)}


def test_conditional_conflict_reloads_and_re_evaluates_boundary_write(monkeypatch):
    first = {"posted_artworks": [_single("PENDING", container_id=None, started_at=None)]}
    second = {"posted_artworks": [_single("PENDING", container_id=None, started_at=None)]}
    loads = iter([(first, "etag-1"), (second, "etag-2")])
    uploads = []
    monkeypatch.setattr(history_tracker, "load_history_with_etag", lambda: next(loads))

    def upload(history, etag):
        uploads.append(etag)
        if etag == "etag-1":
            raise history_tracker.ConcurrentWriteError("conflict")

    monkeypatch.setattr(history_tracker, "_upload_history", upload)

    assert history_tracker.start_publication_attempt(
        ["aic_1"], "container-1"
    ) == 1

    assert first["posted_artworks"][0]["status"] == "PENDING"
    assert second["posted_artworks"][0]["status"] == "PUBLISHING"
    assert second["posted_artworks"][0]["container_id"] == "container-1"
    assert uploads == ["etag-1", "etag-2"]


def test_public_lifecycle_api_rejects_partial_carousel_transition(monkeypatch):
    records = _carousel("PENDING")
    _backend(monkeypatch, records)

    with pytest.raises(RuntimeError, match="whole publication unit"):
        history_tracker.start_publication_attempt(
            [record["id"] for record in records[:-1]], "parent-1"
        )

    assert {record["status"] for record in records} == {"PENDING"}


@pytest.mark.parametrize(
    ("status", "operation"),
    [
        (
            "PUBLISHED",
            lambda: history_tracker.mark_publication_not_published(
                ["aic_1"], "invalid", authoritative=True
            ),
        ),
        (
            "PUBLISHED",
            lambda: history_tracker.start_publication_attempt(
                ["aic_1"], "container-2"
            ),
        ),
        (
            "EXPIRED",
            lambda: history_tracker.confirm_publication(
                ["aic_1"], "media-1", authoritative=True
            ),
        ),
    ],
)
def test_terminal_lifecycle_transitions_are_rejected(monkeypatch, status, operation):
    record = _single(status)
    _backend(monkeypatch, [record])

    with pytest.raises(RuntimeError, match="Illegal|Cannot confirm"):
        operation()

    assert record["status"] == status


def test_reconcile_only_cli_performs_no_claim_or_publish(monkeypatch):
    monkeypatch.setattr(main, "validate_reconciliation_configuration", lambda: None)
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **kwargs: SimpleNamespace(
            inspected=1,
            confirmed_published=0,
            confirmed_not_published=0,
            still_ambiguous=1,
            errors=0,
        ),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: pytest.fail("reconcile-only claimed a package"),
    )

    assert main.main(["--reconcile-publications"]) == 0


def test_reconcile_only_cli_reports_cleanup_failure_separately(monkeypatch):
    monkeypatch.setattr(main, "validate_reconciliation_configuration", lambda: None)
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **kwargs: SimpleNamespace(
            inspected=0,
            confirmed_published=0,
            confirmed_not_published=0,
            still_ambiguous=0,
            errors=0,
            cleanup_inspected=1,
            cleanup_deleted=0,
            cleanup_failures=1,
        ),
    )

    assert main.main(["--reconcile-publications"]) == 1


def test_startup_reconciliation_runs_before_publication(monkeypatch):
    events = []
    monkeypatch.setattr(main, "load_workflow_authorization", lambda: object())
    monkeypatch.setattr(main, "validate_carousel_production_preflight", lambda: {})
    monkeypatch.setattr(
        main.publication_reconciliation,
        "reconcile_publications",
        lambda **kwargs: events.append("reconcile")
        or SimpleNamespace(
            inspected=0,
            confirmed_published=0,
            confirmed_not_published=0,
            still_ambiguous=1,
            errors=0,
        ),
    )
    monkeypatch.setattr(
        main,
        "run_scheduled_carousel_publish",
        lambda **_: events.append("publish") or PUBLISHED,
    )

    assert main.main(SCHEDULED) == 0
    assert events == ["reconcile", "publish"]


@pytest.mark.parametrize("status", ["PUBLISHING", "AMBIGUOUS"])
def test_four_slide_distinct_cover_carousel_reconciles_cleanly(monkeypatch, status):
    records = _carousel(status=status, featured_count=3)
    for record in records:
        record["publish_response_media_id"] = "ig-media-4slide"
    _backend(monkeypatch, records)
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda *args: pytest.fail("Recorded media ID should finalize without status query"),
    )

    units = history_tracker.list_unresolved_publication_units(limit=10, now=NOW)
    assert len(units) == 1
    assert units[0].status == history_tracker.PublicationStatus(status)
    assert len(units[0].artwork_ids) == 4

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert summary.errors == 0
    assert summary.confirmed_published == 1
    assert {record["status"] for record in records} == {"PUBLISHED"}


@pytest.mark.parametrize("status", ["PUBLISHING", "AMBIGUOUS"])
def test_four_slide_composite_cover_carousel_reconciles_cleanly(monkeypatch, status):
    records = [
        {
            "id": f"aic_{index}",
            "publication_id": "carousel-comp-1",
            "publication_type": "CAROUSEL",
            "publication_role": "FEATURED",
            "cover_artwork_id": None,
            "featured_position": index,
            "status": status,
            "reserved_at": "2026-08-26T09:00:00Z",
            "publish_started_at": "2026-08-26T10:00:00Z",
            "container_id": "parent-comp-1",
            "child_container_ids": [f"child-{i}" for i in range(4)],
        }
        for index in range(1, 4)
    ]
    _backend(monkeypatch, records)
    monkeypatch.setattr(
        publication_reconciliation.instagram_poster,
        "get_container_status",
        lambda container_id, token: "FINISHED",
    )

    units = history_tracker.list_unresolved_publication_units(limit=10, now=NOW)
    assert len(units) == 1
    assert units[0].status == history_tracker.PublicationStatus(status)
    assert len(units[0].artwork_ids) == 3

    summary = publication_reconciliation.reconcile_publications(
        access_token="token", now=NOW
    )

    assert summary.errors == 0
    assert summary.still_ambiguous == 1
    assert {record["status"] for record in records} == {"AMBIGUOUS"}
