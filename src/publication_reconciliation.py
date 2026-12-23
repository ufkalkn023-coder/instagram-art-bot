"""Bounded, conservative reconciliation for Instagram publication units."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import logging
from urllib.parse import urlsplit

from src import history_tracker, instagram_poster, r2_media


logger = logging.getLogger(__name__)

STARTUP_RECONCILIATION_LIMIT = 20
MANUAL_RECONCILIATION_LIMIT = 100
STARTUP_RECONCILIATION_MAX_AGE = timedelta(days=30)
PUBLISHING_RECONCILIATION_GRACE = timedelta(minutes=50)
MAX_LOGICAL_NETWORK_CALLS_PER_UNIT = 1


class ReconciliationOutcome(str, Enum):
    CONFIRMED_PUBLISHED = "CONFIRMED_PUBLISHED"
    CONFIRMED_NOT_PUBLISHED = "CONFIRMED_NOT_PUBLISHED"
    STILL_AMBIGUOUS = "STILL_AMBIGUOUS"
    RECONCILIATION_ERROR = "RECONCILIATION_ERROR"


@dataclass(frozen=True)
class PublicationReconciliationResult:
    publication_id: str
    previous_status: str
    outcome: ReconciliationOutcome
    evidence: str


@dataclass(frozen=True)
class ReconciliationSummary:
    inspected: int
    confirmed_published: int
    confirmed_not_published: int
    still_ambiguous: int
    errors: int
    cleanup_inspected: int
    cleanup_deleted: int
    cleanup_failures: int
    results: tuple[PublicationReconciliationResult, ...]


def _result(
    unit: history_tracker.PublicationUnit,
    outcome: ReconciliationOutcome,
    evidence: str,
) -> PublicationReconciliationResult:
    previous = unit.status.value if unit.status is not None else ",".join(unit.record_statuses)
    logger.info(
        "publication_reconciliation publication_id=%s previous=%s result=%s evidence=%s",
        unit.publication_id,
        previous,
        outcome.value,
        evidence,
    )
    return PublicationReconciliationResult(
        publication_id=unit.publication_id,
        previous_status=previous,
        outcome=outcome,
        evidence=evidence,
    )


def _reconcile_unit(
    unit: history_tracker.PublicationUnit,
    *,
    access_token: str,
    now: datetime,
) -> PublicationReconciliationResult | None:
    if unit.status is None:
        return _result(
            unit,
            ReconciliationOutcome.RECONCILIATION_ERROR,
            "inconsistent_publication_unit_metadata_or_state",
        )

    if unit.status is history_tracker.PublicationStatus.PENDING:
        if unit.reserved_at is None:
            return _result(
                unit,
                ReconciliationOutcome.RECONCILIATION_ERROR,
                "pending_reservation_timestamp_missing",
            )
        if now - unit.reserved_at < history_tracker.PENDING_RESERVATION_TTL:
            return None
        history_tracker.record_reconciliation_result(
            unit.artwork_ids,
            expected_publication_id=unit.publication_id,
            target_status=history_tracker.PublicationStatus.EXPIRED,
            result=ReconciliationOutcome.CONFIRMED_NOT_PUBLISHED.value,
            evidence="pending_ttl_expired_before_publish_boundary",
            authoritative=True,
            expected_status=unit.status,
            now=now,
        )
        return _result(
            unit,
            ReconciliationOutcome.CONFIRMED_NOT_PUBLISHED,
            "pending_ttl_expired_before_publish_boundary",
        )

    if (
        unit.status is history_tracker.PublicationStatus.PUBLISHING
        and unit.publish_started_at is not None
        and now - unit.publish_started_at < PUBLISHING_RECONCILIATION_GRACE
    ):
        return None

    if unit.publish_response_media_id:
        history_tracker.record_reconciliation_result(
            unit.artwork_ids,
            expected_publication_id=unit.publication_id,
            target_status=history_tracker.PublicationStatus.PUBLISHED,
            result=ReconciliationOutcome.CONFIRMED_PUBLISHED.value,
            evidence="durable_media_publish_response_id",
            media_id=unit.publish_response_media_id,
            authoritative=True,
            expected_status=unit.status,
            now=now,
        )
        return _result(
            unit,
            ReconciliationOutcome.CONFIRMED_PUBLISHED,
            "durable_media_publish_response_id",
        )

    if not unit.container_id:
        history_tracker.record_reconciliation_result(
            unit.artwork_ids,
            expected_publication_id=unit.publication_id,
            target_status=history_tracker.PublicationStatus.AMBIGUOUS,
            result=ReconciliationOutcome.STILL_AMBIGUOUS.value,
            evidence="creation_container_id_missing",
            expected_status=unit.status,
            now=now,
        )
        return _result(
            unit,
            ReconciliationOutcome.STILL_AMBIGUOUS,
            "creation_container_id_missing",
        )

    try:
        container_status = instagram_poster.get_container_status(
            unit.container_id, access_token
        )
    except Exception as error:
        evidence = f"container_status_error:{type(error).__name__}"
        history_tracker.record_reconciliation_result(
            unit.artwork_ids,
            expected_publication_id=unit.publication_id,
            target_status=None,
            result=ReconciliationOutcome.RECONCILIATION_ERROR.value,
            evidence=evidence,
            expected_status=unit.status,
            now=now,
        )
        return _result(unit, ReconciliationOutcome.RECONCILIATION_ERROR, evidence)

    if container_status == "PUBLISHED":
        history_tracker.record_reconciliation_result(
            unit.artwork_ids,
            expected_publication_id=unit.publication_id,
            target_status=history_tracker.PublicationStatus.AMBIGUOUS,
            result=ReconciliationOutcome.STILL_AMBIGUOUS.value,
            evidence="container_status:PUBLISHED_media_identity_missing",
            expected_status=unit.status,
            now=now,
        )
        return _result(
            unit,
            ReconciliationOutcome.STILL_AMBIGUOUS,
            "container_status:PUBLISHED_media_identity_missing",
        )

    # Once media_publish may have been sent, the creation container's later
    # status cannot establish that no media was published from that attempt.
    evidence = f"container_status:{container_status}"
    history_tracker.record_reconciliation_result(
        unit.artwork_ids,
        expected_publication_id=unit.publication_id,
        target_status=history_tracker.PublicationStatus.AMBIGUOUS,
        result=ReconciliationOutcome.STILL_AMBIGUOUS.value,
        evidence=evidence,
        expected_status=unit.status,
        now=now,
    )
    return _result(unit, ReconciliationOutcome.STILL_AMBIGUOUS, evidence)


def _best_effort_permalink(media_id: str, access_token: str) -> str | None:
    try:
        permalink = instagram_poster.get_instagram_permalink(media_id, access_token)
    except Exception as error:
        logger.warning(
            "operator_media_id_recovery_permalink_failed error=%s",
            type(error).__name__,
        )
        return None
    if not isinstance(permalink, str) or permalink != permalink.strip():
        return None
    try:
        parsed = urlsplit(permalink)
        if parsed.scheme != "https" or not parsed.netloc:
            return None
        parsed.port
    except ValueError:
        return None
    return permalink


def recover_publication_media_id(
    *,
    publication_id: str,
    media_id: str,
    access_token: str,
    now: datetime | None = None,
) -> PublicationReconciliationResult:
    """Finalize one operator-identified published unit without publishing media."""
    if (
        not isinstance(publication_id, str)
        or not publication_id
        or publication_id != publication_id.strip()
    ):
        raise ValueError("Publication ID must be a non-empty trimmed string")
    if not isinstance(media_id, str) or not media_id or media_id != media_id.strip():
        raise ValueError("Instagram media ID must be a non-empty trimmed string")
    if not access_token:
        raise ValueError("Instagram access token is required for recovery")
    reconciliation_time = now or datetime.now(timezone.utc)
    if reconciliation_time.tzinfo is None or reconciliation_time.utcoffset() is None:
        raise ValueError("Recovery time must be timezone-aware")
    reconciliation_time = reconciliation_time.astimezone(timezone.utc)
    units = history_tracker.list_unresolved_publication_units(
        limit=1,
        now=reconciliation_time,
        max_age=None,
        publication_id=publication_id,
    )
    if len(units) != 1:
        raise ValueError("Publication must currently be unresolved")
    unit = units[0]
    if unit.status not in {
        history_tracker.PublicationStatus.PUBLISHING,
        history_tracker.PublicationStatus.AMBIGUOUS,
    }:
        raise ValueError("Publication must currently be PUBLISHING or AMBIGUOUS")
    if not unit.container_id or unit.container_id != unit.container_id.strip():
        raise ValueError("Publication requires a durable container ID for recovery")
    container_status = instagram_poster.get_container_status(
        unit.container_id, access_token
    )
    if container_status != "PUBLISHED":
        raise ValueError("Publication container status must be PUBLISHED for recovery")
    try:
        returned_media_id = instagram_poster.get_instagram_media_id(
            media_id, access_token
        )
    except Exception as error:
        raise ValueError("Operator-supplied Instagram media ID could not be verified") from error
    if returned_media_id != media_id:
        raise ValueError("Operator-supplied Instagram media ID did not match Graph identity")

    history_tracker.record_reconciliation_result(
        unit.artwork_ids,
        expected_publication_id=unit.publication_id,
        target_status=history_tracker.PublicationStatus.PUBLISHED,
        result=ReconciliationOutcome.CONFIRMED_PUBLISHED.value,
        evidence="operator_supplied_media_id_verified",
        media_id=media_id,
        expected_status=unit.status,
        now=reconciliation_time,
    )
    permalink = _best_effort_permalink(media_id, access_token)
    if permalink is not None:
        try:
            history_tracker.record_reconciliation_result(
                unit.artwork_ids,
                expected_publication_id=unit.publication_id,
                target_status=history_tracker.PublicationStatus.PUBLISHED,
                result=ReconciliationOutcome.CONFIRMED_PUBLISHED.value,
                evidence="operator_supplied_media_id_verified",
                media_id=media_id,
                expected_status=history_tracker.PublicationStatus.PUBLISHED,
                now=reconciliation_time,
                permalink=permalink,
            )
        except Exception as error:
            logger.warning(
                "operator_media_id_recovery_permalink_persistence_failed error=%s",
                type(error).__name__,
            )
    return _result(
        unit,
        ReconciliationOutcome.CONFIRMED_PUBLISHED,
        "operator_supplied_media_id_verified",
    )


def _unexplained_posts(rows: list, since: datetime, explained: set[str]) -> list[str]:
    """Posts from ``since`` on that no receipt explains.

    Raises unless the list holds an older post with a receipt: that shows it is this account's list and
    reaches back past ``since``. An empty, foreign or cut-off list would otherwise look like "no post".
    """
    posts = [(row["id"], row["media_type"], datetime.strptime(row["timestamp"], "%Y-%m-%dT%H:%M:%S%z"))
             for row in rows]
    if not any(posted < since and media_id in explained for media_id, _, posted in posts):
        raise ValueError("The recent media list does not reach back to a post with a receipt")
    # A Feed publication holds only images, so a video is a Reel someone posted by hand.
    return [media_id for media_id, kind, posted in posts
            if posted >= since and kind != "VIDEO" and media_id not in explained]


def close_unpublished(
    *,
    publication_id: str,
    expected_generation: int,
    evidence: str,
    account_id: str,
    access_token: str,
    apply: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    """Release one AMBIGUOUS Feed publication that a person checked is not on the profile.

    Meta is only read, and any sign of a live post or any unreadable answer refuses. Without
    ``apply`` nothing is written.
    """
    from src import publication_state
    from src.feed_schedule import FeedScheduleError

    now = now or datetime.now(timezone.utc)
    evidence = " ".join(evidence.split())
    if not evidence:
        raise FeedScheduleError("CLOSE_EVIDENCE_REQUIRED")
    store = publication_state.PublicationStateStore()
    if store.load_safety()[0].generation != expected_generation:
        raise publication_state.StateConflictError("Schedule expected generation changed")
    units = history_tracker.list_unresolved_publication_units(
        limit=1, now=now, max_age=None, publication_id=publication_id)
    unit = units[0] if units else None
    if (unit is None or unit.status is not history_tracker.PublicationStatus.AMBIGUOUS
            or not unit.container_id or unit.publish_started_at is None or unit.publish_response_media_id):
        raise FeedScheduleError("CLOSE_REQUIRES_AN_AMBIGUOUS_PUBLICATION_WITHOUT_A_MEDIA_ID")
    if now - unit.publish_started_at < PUBLISHING_RECONCILIATION_GRACE:
        raise FeedScheduleError("CLOSE_ATTEMPT_TOO_RECENT")
    try:
        container_status = instagram_poster.get_container_status(unit.container_id, access_token)
        # An hour of margin: Meta may date a post by its container, which is older than the attempt.
        unexplained = _unexplained_posts(
            instagram_poster.get_recent_media(account_id, access_token),
            unit.publish_started_at - timedelta(hours=1),
            {receipt.instagram_media_id for receipt in store.load_receipts()[0].records},
        )
    except Exception as error:
        logger.warning("close_unpublished_evidence_unreadable error=%s", type(error).__name__)
        raise FeedScheduleError("CLOSE_META_ANSWER_UNREADABLE") from error
    if container_status not in {"FINISHED", "ERROR", "EXPIRED"}:  # IN_PROGRESS may still go live
        raise FeedScheduleError(f"CLOSE_REFUSED_CONTAINER_IS_{container_status}")
    if unexplained:
        raise FeedScheduleError(f"CLOSE_REFUSED_UNEXPLAINED_POSTS: {','.join(unexplained)}")

    result: dict[str, object] = {"publication_id": publication_id, "works": len(unit.artwork_ids),
                                 "container_status": container_status, "applied": apply}
    if apply:
        reason = publication_state.OPERATOR_NOT_PUBLISHED
        history_tracker.mark_publication_not_published(
            unit.artwork_ids, f"{reason}:{evidence}", authoritative=True, expected_publication_id=publication_id)
        cleanup = r2_media.cleanup_publication_media(publication_id, reason=reason)
        if cleanup.complete:
            history_tracker.acknowledge_staging_media_cleanup(publication_id)
        result["media_cleanup_complete"] = cleanup.complete
    result["safety_generation"] = store.load_safety()[0].generation
    return result


def reconcile_publications(
    *,
    access_token: str,
    limit: int = STARTUP_RECONCILIATION_LIMIT,
    max_age: timedelta | None = STARTUP_RECONCILIATION_MAX_AGE,
    now: datetime | None = None,
) -> ReconciliationSummary:
    """Reconcile bounded units without allowing one failure to abort the scan."""
    if not access_token:
        raise ValueError("Instagram access token is required for reconciliation")
    # A missing documentary receipt is repaired without another Meta publish.
    from src import publication_state
    import os
    if os.environ.get("CLOUDFLARE_STATE_R2_BUCKET_NAME", "").strip():
        state_store = publication_state.PublicationStateStore()
        state_store.load_safety()
        state_store.load_receipts()
        publication_state.replay_pending_receipts(state_store)
    reconciliation_time = now or datetime.now(timezone.utc)
    if reconciliation_time.tzinfo is None or reconciliation_time.utcoffset() is None:
        raise ValueError("Reconciliation time must be timezone-aware")
    reconciliation_time = reconciliation_time.astimezone(timezone.utc)
    units = history_tracker.list_unresolved_publication_units(
        limit=limit,
        now=reconciliation_time,
        max_age=max_age,
    )
    results: list[PublicationReconciliationResult] = []
    for unit in units:
        try:
            result = _reconcile_unit(
                unit,
                access_token=access_token,
                now=reconciliation_time,
            )
        except Exception as error:
            logger.exception(
                "publication_reconciliation publication_id=%s result=%s error=%s",
                unit.publication_id,
                ReconciliationOutcome.RECONCILIATION_ERROR.value,
                type(error).__name__,
            )
            result = _result(
                unit,
                ReconciliationOutcome.RECONCILIATION_ERROR,
                f"history_update_error:{type(error).__name__}",
            )
        if result is not None:
            results.append(result)

    cleanup_inspected = 0
    cleanup_deleted = 0
    cleanup_failures = 0
    try:
        cleanup_publication_ids = (
            history_tracker.list_staging_media_cleanup_publication_ids(limit=limit)
        )
    except Exception as error:
        cleanup_publication_ids = []
        cleanup_failures = 1
        logger.exception(
            "r2_publication_cleanup_summary result=queue_read_failed error=%s",
            type(error).__name__,
        )
    for publication_id in cleanup_publication_ids:
        cleanup_inspected += 1
        cleanup = r2_media.cleanup_publication_media(
            publication_id,
            reason="authoritative_expired_recovery",
        )
        cleanup_deleted += cleanup.deleted
        if not cleanup.complete:
            cleanup_failures += 1
            continue
        try:
            history_tracker.acknowledge_staging_media_cleanup(publication_id)
        except Exception as error:
            cleanup_failures += 1
            logger.exception(
                "r2_publication_cleanup_summary publication_id=%s "
                "result=ack_failed error=%s",
                publication_id,
                type(error).__name__,
            )

    return ReconciliationSummary(
        inspected=len(units),
        confirmed_published=sum(
            result.outcome is ReconciliationOutcome.CONFIRMED_PUBLISHED
            for result in results
        ),
        confirmed_not_published=sum(
            result.outcome is ReconciliationOutcome.CONFIRMED_NOT_PUBLISHED
            for result in results
        ),
        still_ambiguous=sum(
            result.outcome is ReconciliationOutcome.STILL_AMBIGUOUS
            for result in results
        ),
        errors=sum(
            result.outcome is ReconciliationOutcome.RECONCILIATION_ERROR
            for result in results
        ),
        cleanup_inspected=cleanup_inspected,
        cleanup_deleted=cleanup_deleted,
        cleanup_failures=cleanup_failures,
        results=tuple(results),
    )
