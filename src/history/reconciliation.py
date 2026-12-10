"""Unresolved publication discovery, staging media cleanup, and reconciliation results."""

import copy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable
from src.carousel_policy import (
    MAX_TOTAL_SLIDES,
)
from src.models import (
    normalize_artwork_id,
)
from src import r2_media, publication_state
from src.history.common import (
    ConcurrentWriteError,
    CorruptedHistoryError,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    MAX_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_TOTAL_SLIDES,
    PublicationStatus,
    PublicationUnit,
    STAGING_MEDIA_CLEANUP_QUEUE_KEY,
    _parse_reserved_at,
    _publication_key,
    _set_status,
    _uniform_status,
    _utc_timestamp,
    logger,
)
from src.history.validation import (
    _validated_staging_media_cleanup_queue,
)
from src.history.storage import (
    _conditional_publication_update,
    _enqueue_staging_media_cleanup,
    _publication_records,
    _restore_history_snapshot_in_place,
    _upload_history,
    load_history_with_etag,
)
from src.history.lifecycle import (
    _finalize_publication_history,
)


def list_unresolved_publication_units(
    *,
    limit: int,
    now: datetime | None = None,
    max_age: timedelta | None = None,
    publication_id: str | None = None,
) -> list[PublicationUnit]:
    """Return bounded unresolved publication units, newest first."""
    if limit < 1:
        raise ValueError("Publication reconciliation limit must be positive")
    if publication_id is not None:
        if (
            not isinstance(publication_id, str)
            or not publication_id
            or publication_id != publication_id.strip()
        ):
            raise ValueError("Publication ID must be a non-empty trimmed string")
    reference_time = now or datetime.now(timezone.utc)
    if reference_time.tzinfo is None or reference_time.utcoffset() is None:
        raise ValueError("Reconciliation time must be timezone-aware")
    reference_time = reference_time.astimezone(timezone.utc)
    history, _ = load_history_with_etag()
    groups: dict[str, list[Dict[str, Any]]] = {}
    group_order: list[str] = []
    unresolved_keys: set[str] = set()
    for item in history.get("posted_artworks", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("status", "")).upper() in {
            PublicationStatus.PENDING.value,
            PublicationStatus.PUBLISHING.value,
            PublicationStatus.AMBIGUOUS.value,
        } and (publication_id is None or _publication_key(item) == publication_id):
            unresolved_keys.add(_publication_key(item))

    for item in reversed(history.get("posted_artworks", [])):
        if not isinstance(item, dict):
            continue
        key = _publication_key(item)
        if key not in unresolved_keys:
            continue
        if key not in groups:
            groups[key] = []
            group_order.append(key)
        groups[key].append(item)

    units: list[PublicationUnit] = []
    for key in group_order:
        records = list(reversed(groups[key]))
        statuses = tuple(str(record.get("status", "")).upper() for record in records)
        publication_types = {
            str(record.get("publication_type", "SINGLE")).upper()
            for record in records
        }
        container_values = {
            record.get("container_id")
            if isinstance(record.get("container_id"), str)
            else None
            for record in records
        }
        child_values = {
            tuple(record.get("child_container_ids", ()))
            if isinstance(record.get("child_container_ids", ()), list)
            else ()
            for record in records
        }
        response_media_values = {
            record.get("publish_response_media_id")
            if isinstance(record.get("publish_response_media_id"), str)
            else None
            for record in records
        }
        artwork_ids = tuple(
            normalize_artwork_id(record["id"])
            for record in records
            if isinstance(record.get("id"), str)
        )
        publication_type = next(iter(publication_types))
        cover_count = sum(
            record.get("publication_role") == "COVER" for record in records
        )
        featured_count = sum(
            record.get("publication_role") == "FEATURED" for record in records
        )
        featured_positions = {
            record.get("featured_position")
            for record in records
            if record.get("publication_role") == "FEATURED"
        }
        distinct_cover_shape = (
            MIN_RESERVED_TOTAL_SLIDES <= len(records) <= MAX_TOTAL_SLIDES
            and cover_count == 1
            and featured_count == len(records) - 1
            and featured_positions == set(range(1, len(records)))
        )
        composite_cover_shape = (
            MIN_RESERVED_FEATURED_WORKS <= len(records) <= MAX_RESERVED_FEATURED_WORKS
            and cover_count == 0
            and featured_count == len(records)
            and all(record.get("cover_artwork_id") is None for record in records)
            and featured_positions == set(range(1, len(records) + 1))
        )
        shape_is_valid = (
            len(artwork_ids) == len(records)
            and len(artwork_ids) == len(set(artwork_ids))
            and (
                (publication_type == "SINGLE" and len(records) == 1)
                or (
                    publication_type == "CAROUSEL"
                    and (distinct_cover_shape or composite_cover_shape)
                )
            )
        )
        metadata_is_consistent = (
            len(publication_types) == 1
            and len(container_values) == 1
            and len(child_values) == 1
            and len(response_media_values) == 1
            and shape_is_valid
        )
        try:
            status = (
                PublicationStatus(statuses[0])
                if len(set(statuses)) == 1 and metadata_is_consistent
                else None
            )
        except ValueError:
            status = None
        reserved_at = _parse_reserved_at(records[0].get("reserved_at"))
        publish_started_at = _parse_reserved_at(
            records[0].get("publish_started_at", records[0].get("publishing_at"))
        )
        lifecycle_at = publish_started_at or _parse_reserved_at(
            records[0].get("ambiguous_at")
        ) or reserved_at
        if max_age is not None and lifecycle_at is not None:
            if reference_time - lifecycle_at > max_age:
                continue
        child_ids = records[0].get("child_container_ids")
        child_container_ids = (
            tuple(value for value in child_ids if isinstance(value, str) and value)
            if isinstance(child_ids, list)
            else ()
        )
        media_id = records[0].get("publish_response_media_id")
        container_id = records[0].get("container_id")
        units.append(
            PublicationUnit(
                publication_id=key,
                publication_type=publication_type,
                artwork_ids=artwork_ids,
                status=status,
                record_statuses=statuses,
                container_id=container_id if isinstance(container_id, str) and container_id else None,
                child_container_ids=child_container_ids,
                publish_started_at=publish_started_at,
                publish_response_media_id=media_id if isinstance(media_id, str) and media_id else None,
                reserved_at=reserved_at,
            )
        )
        if len(units) == limit:
            break
    return units


def list_staging_media_cleanup_publication_ids(*, limit: int) -> list[str]:
    """Return a bounded queue of authoritatively expired publication prefixes.

    Active or published state always wins over a stale queue entry. Malformed queue
    state fails closed and yields no destructive work.
    """
    if limit < 1:
        raise ValueError("Staging-media cleanup limit must be positive")
    history, _ = load_history_with_etag()
    try:
        queue = _validated_staging_media_cleanup_queue(history)
    except CorruptedHistoryError:
        logger.exception("staging_media_cleanup_queue_invalid result=keep_all")
        return []

    blocked_publication_ids = {
        item["publication_id"]
        for item in history.get("posted_artworks", [])
        if isinstance(item, dict)
        and r2_media.is_valid_publication_id(item.get("publication_id"))
        and str(item.get("status", "")).upper()
        != PublicationStatus.EXPIRED.value
    }
    for publication in history.get("publications", []):
        if isinstance(publication, dict) and r2_media.is_valid_publication_id(
            publication.get("id")
        ):
            blocked_publication_ids.add(publication["id"])

    selected: list[str] = []
    for entry in queue:
        publication_id = entry["publication_id"]
        if publication_id in blocked_publication_ids:
            logger.warning(
                "staging_media_cleanup_skipped publication_id=%s "
                "reason=active_or_published_state",
                publication_id,
            )
            continue
        selected.append(publication_id)
        if len(selected) == limit:
            break
    return selected


def acknowledge_staging_media_cleanup(publication_id: str) -> bool:
    """Remove one cleanup queue entry after idempotent R2 cleanup succeeds."""
    normalized = r2_media.validate_publication_id(publication_id)
    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        queue = _validated_staging_media_cleanup_queue(history)
        retained = [
            entry for entry in queue if entry["publication_id"] != normalized
        ]
        if len(retained) == len(queue):
            return False
        history[STAGING_MEDIA_CLEANUP_QUEUE_KEY] = retained
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            logger.warning(
                "staging_media_cleanup_ack_conflict publication_id=%s retry=%s/%s",
                normalized,
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        return True
    raise AssertionError("unreachable")


def record_reconciliation_result(
    artwork_ids: Iterable[str],
    *,
    target_status: PublicationStatus | None,
    result: str,
    evidence: str,
    media_id: str | None = None,
    authoritative: bool = False,
    expected_status: PublicationStatus | None = None,
    now: datetime | None = None,
    permalink: str | None = None,
    expected_publication_id: str | None = None,
) -> int:
    """Atomically record one publication-level reconciliation result."""
    reconciled_at = _utc_timestamp(now)

    if target_status is PublicationStatus.PUBLISHED and media_id:
        canonical_ids = [normalize_artwork_id(value) for value in artwork_ids]
        if not canonical_ids:
            raise ValueError("Publication reconciliation requires artwork IDs")
        for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
            history, etag = load_history_with_etag()
            original_history = copy.deepcopy(history)
            publication_id, records = _publication_records(history, canonical_ids)
            if "_safety_state" in history and not expected_publication_id:
                raise publication_state.StateValidationError(
                    "Live reconciliation requires its reservation ID"
                )
            if expected_publication_id is not None and publication_id != expected_publication_id:
                raise RuntimeError("Publication reservation was replaced")
            current = _uniform_status(records)
            if expected_status is not None and current is not expected_status:
                if current is PublicationStatus.PUBLISHED:
                    return 0
                raise RuntimeError(
                    "Publication state changed while reconciliation was in progress"
                )
            publication_types = {
                str(record.get("publication_type", "single")).casefold()
                for record in records
            }
            if len(publication_types) != 1:
                raise RuntimeError("Publication unit has inconsistent publication types")
            publication_type = next(iter(publication_types))
            theme_values = {
                record.get("theme_id", record.get("theme")) for record in records
            }
            theme = next(iter(theme_values)) if len(theme_values) == 1 else None
            content_type_values = {
                record.get("content_type") for record in records if record.get("content_type")
            }
            content_type = (
                next(iter(content_type_values))
                if len(content_type_values) == 1
                else None
            )
            _, changed = _finalize_publication_history(
                history,
                canonical_ids,
                media_id.strip(),
                publication_type,
                publication_id,
                theme,
                content_type,
                permalink,
                allowed_statuses=frozenset(
                    {PublicationStatus.PUBLISHING, PublicationStatus.AMBIGUOUS}
                ),
            )
            if not changed:
                return 0
            for record in records:
                record["last_reconciled_at"] = reconciled_at
                record["reconciliation_attempt_count"] = int(
                    record.get("reconciliation_attempt_count", 0)
                ) + 1
                record["reconciliation_result"] = result
                record["reconciliation_evidence"] = evidence
            try:
                _upload_history(history, etag)
            except ConcurrentWriteError:
                _restore_history_snapshot_in_place(history, original_history)
                if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                    raise
                logger.warning(
                    "reconciliation_history_conflict publication_id=%s retry=%s/%s",
                    publication_id,
                    attempt + 1,
                    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
                )
                continue
            except Exception:
                _restore_history_snapshot_in_place(history, original_history)
                raise
            if "_safety_state" in history:
                publication_state.synchronize_receipt(publication_id)
            return len(records)
        raise AssertionError("unreachable")

    def mutation(publication_id, records):
        current = _uniform_status(records)
        if expected_status is not None and current is not expected_status:
            if current is PublicationStatus.PUBLISHED:
                return 0, False
            raise RuntimeError(
                "Publication state changed while reconciliation was in progress"
            )
        if target_status is not None and current is not target_status:
            _set_status(records, target_status, authoritative=authoritative)
        for record in records:
            record["last_reconciled_at"] = reconciled_at
            record["reconciliation_attempt_count"] = int(
                record.get("reconciliation_attempt_count", 0)
            ) + 1
            record["reconciliation_result"] = result
            record["reconciliation_evidence"] = evidence
            if target_status is PublicationStatus.AMBIGUOUS:
                record["ambiguous_at"] = record.get("ambiguous_at", reconciled_at)
                record["ambiguity_reason"] = evidence
            elif target_status is PublicationStatus.PUBLISHED:
                record["posted_at"] = record.get("posted_at", reconciled_at)
                if media_id:
                    record["media_id"] = media_id
                    record["publish_response_media_id"] = media_id
            elif target_status is PublicationStatus.EXPIRED:
                record["expired_at"] = reconciled_at
                record["expiration_reason"] = evidence
        return len(records), True

    def queue_cleanup(history, publication_id, records):
        if target_status is PublicationStatus.EXPIRED and authoritative:
            _enqueue_staging_media_cleanup(
                history,
                publication_id,
                records,
                eligible_at=reconciled_at,
                reason=evidence,
            )

    return _conditional_publication_update(
        artwork_ids, mutation, history_mutation=queue_cleanup,
        expected_publication_id=expected_publication_id,
    )
