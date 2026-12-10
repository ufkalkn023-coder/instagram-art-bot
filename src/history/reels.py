"""Reel reservation lifecycle, permalink recording, and Reel staging cleanup bookkeeping."""

import copy
import os
import uuid
from datetime import datetime, timedelta, timezone
from uuid import UUID
from typing import Any, Callable, Dict
from src.models import (
    ReelPublicationRecord,
    ReelPublicationStatus,
    ReelReleaseIdentity,
    ReelReservationRecord,
    ValidatedReelHistory,
    normalize_artwork_id,
)
from src import r2_media, publication_state
from src.production_authorization import ProductionAuthorization
from src.history.common import (
    ConcurrentWriteError,
    CorruptedHistoryError,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    _MutationResult,
    _parse_reserved_at,
    _utc_timestamp,
    logger,
)
from src.history.validation import (
    _grid_publication_count,
    _validated_publications,
    _validated_reel_history,
)
from src.history.storage import (
    _require_production_authorization,
    _restore_history_snapshot_in_place,
    _upload_history,
    load_history_with_etag,
)
from src.history.queries import (
    artwork_is_globally_protected,
)


def reserve_reel(
    artwork_id: str,
    release_identity: ReelReleaseIdentity,
    publication_id: str | None = None,
    authorization: ProductionAuthorization | None = None,
) -> str:
    """Atomically reserve one Reel while protecting the shared artwork pool."""
    if not isinstance(artwork_id, str) or not artwork_id.strip():
        raise ValueError("Reel artwork ID must be a nonempty string")
    canonical_artwork_id = normalize_artwork_id(artwork_id.strip())
    if not isinstance(release_identity, ReelReleaseIdentity):
        raise TypeError("release_identity must be a ReelReleaseIdentity")
    if release_identity.reel_id != canonical_artwork_id:
        raise ValueError("Reel release identity must match the canonical artwork ID")

    stable_publication_id = publication_id or str(uuid.uuid4())
    try:
        stable_publication_id = str(UUID(stable_publication_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Reel publication ID must be a UUID") from exc

    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        now = datetime.now(timezone.utc)
        try:
            _require_production_authorization(history, authorization, now)
            reel_history = _validated_reel_history(history)
            existing = next(
                (
                    reservation
                    for reservation in reel_history.reservations
                    if reservation.publication_id == stable_publication_id
                ),
                None,
            )
            if existing is not None:
                if (
                    normalize_artwork_id(existing.artwork_id) == canonical_artwork_id
                    and existing.release_identity == release_identity
                ):
                    return stable_publication_id
                raise RuntimeError("Reel reservation replay has conflicting identity")

            if artwork_is_globally_protected(history, canonical_artwork_id, now=now):
                raise RuntimeError(
                    f"Artwork {canonical_artwork_id} is already protected by history"
                )

            history.setdefault("reel_reservations", []).append(
                {
                    "publication_id": stable_publication_id,
                    "artwork_id": canonical_artwork_id,
                    "status": ReelPublicationStatus.PENDING.value,
                    "reserved_at": _utc_timestamp(now),
                    "release_identity": release_identity.model_dump(mode="json"),
                }
            )
            if authorization is not None:
                history["consumed_authorizations"].append({
                    "key": authorization.key,
                    "run_id": authorization.run_id,
                    "publication_id": stable_publication_id,
                    "consumed_at": _utc_timestamp(now),
                })
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            logger.warning(
                "reel_reservation_history_conflict publication_id=%s retry=%s/%s",
                stable_publication_id,
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        logger.info("Reserved Reel artwork %s in R2 history (PENDING).", canonical_artwork_id)
        return stable_publication_id
    raise AssertionError("unreachable")


def _reel_lifecycle_inputs(
    publication_id: str, release_identity: ReelReleaseIdentity
) -> str:
    """Validate immutable identity inputs shared by Reel lifecycle mutations."""
    if not isinstance(publication_id, str):
        raise ValueError("Reel publication ID must be a UUID")
    try:
        normalized_publication_id = str(UUID(publication_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Reel publication ID must be a UUID") from exc
    if not isinstance(release_identity, ReelReleaseIdentity):
        raise TypeError("release_identity must be a ReelReleaseIdentity")
    return normalized_publication_id


def _conditional_reel_update(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    mutation: Callable[
        [
            Dict[str, Any],
            ValidatedReelHistory,
            ReelReservationRecord,
            Dict[str, Any],
        ],
        tuple[_MutationResult, bool],
    ],
) -> _MutationResult:
    """Run one Reel lifecycle mutation under bounded reload-and-CAS semantics."""
    normalized_publication_id = _reel_lifecycle_inputs(
        publication_id, release_identity
    )
    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        try:
            reel_history = _validated_reel_history(history)
            reservation = next(
                (
                    record
                    for record in reel_history.reservations
                    if record.publication_id == normalized_publication_id
                ),
                None,
            )
            if reservation is None:
                raise RuntimeError(
                    f"Missing Reel reservation: {normalized_publication_id}"
                )
            if reservation.release_identity != release_identity:
                raise RuntimeError("Reel lifecycle replay has conflicting release identity")

            raw_reservations = history.get("reel_reservations")
            if not isinstance(raw_reservations, list):
                raise CorruptedHistoryError("reel_reservations must be a list")
            raw_reservation = next(
                (
                    record
                    for record in raw_reservations
                    if isinstance(record, dict)
                    and record.get("publication_id") == reservation.publication_id
                ),
                None,
            )
            if raw_reservation is None:
                raise CorruptedHistoryError(
                    "Validated Reel reservation is not mutable history state"
                )

            result, changed = mutation(
                history, reel_history, reservation, raw_reservation
            )
            if changed:
                # Validate the complete additive state before committing it.
                _validated_reel_history(history)
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        if not changed:
            return result
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            logger.warning(
                "reel_lifecycle_history_conflict publication_id=%s retry=%s/%s",
                normalized_publication_id,
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        return result
    raise AssertionError("unreachable")


def get_reel_reservation(publication_id: str) -> ReelReservationRecord:
    """Return one validated durable Reel lifecycle record."""
    if not isinstance(publication_id, str):
        raise ValueError("Reel publication ID must be a UUID")
    try:
        normalized_publication_id = str(UUID(publication_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Reel publication ID must be a UUID") from exc
    history, _ = load_history_with_etag()
    reel_history = _validated_reel_history(history)
    reservation = next(
        (
            record
            for record in reel_history.reservations
            if record.publication_id == normalized_publication_id
        ),
        None,
    )
    if reservation is None:
        raise RuntimeError(f"Missing Reel reservation: {normalized_publication_id}")
    return reservation


def record_reel_staging(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    upload: r2_media.TempReelUpload,
    *,
    now: datetime | None = None,
) -> ReelReservationRecord:
    """Persist a validated Reel R2 handle while the reservation is PENDING."""
    normalized_publication_id = _reel_lifecycle_inputs(
        publication_id, release_identity
    )
    if not isinstance(upload, r2_media.TempReelUpload):
        raise TypeError("upload must be a TempReelUpload")
    if upload.publication_id != normalized_publication_id:
        raise RuntimeError("Reel staging upload is not owned by this publication")
    r2_media.validate_owned_reel_object_key(upload.object_key, normalized_publication_id)
    staged_at = _utc_timestamp(now)

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is not ReelPublicationStatus.PENDING:
            raise RuntimeError("Reel staging may only be recorded while PENDING")
        existing = reservation.staging
        if existing is not None:
            if (
                existing.object_key == upload.object_key
                and existing.public_url == upload.public_url
            ):
                return reservation, False
            raise RuntimeError("Reel reservation already has conflicting staging")
        raw_reservation["staging"] = {
            "object_key": upload.object_key,
            "public_url": upload.public_url,
            "staged_at": staged_at,
        }
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def start_reel_publication_attempt(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    container_id: str,
    *,
    now: datetime | None = None,
) -> ReelReservationRecord:
    """Durably cross the Reel media_publish boundary after staging succeeds."""
    _reel_lifecycle_inputs(publication_id, release_identity)
    if not isinstance(container_id, str) or not container_id.strip():
        raise ValueError("A non-empty Reel container ID is required")
    container_id = container_id.strip()
    started_at = _utc_timestamp(now)

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is ReelPublicationStatus.PUBLISHING:
            if reservation.container_id == container_id:
                return reservation, False
            raise RuntimeError(
                "Reel reservation is already crossing a different publish boundary"
            )
        if reservation.status is not ReelPublicationStatus.PENDING:
            raise RuntimeError(
                f"Cannot start Reel publication from {reservation.status.value}"
            )
        if reservation.staging is None:
            raise RuntimeError("Reel staging must be durable before PUBLISHING")
        raw_reservation["status"] = ReelPublicationStatus.PUBLISHING.value
        raw_reservation["container_id"] = container_id
        raw_reservation["publish_started_at"] = started_at
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def record_reel_publish_response(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    media_id: str,
) -> ReelReservationRecord:
    """Persist the media_publish receipt before any Reel finalization."""
    _reel_lifecycle_inputs(publication_id, release_identity)
    if not isinstance(media_id, str) or not media_id.strip():
        raise ValueError("A non-empty Instagram media ID is required")
    media_id = media_id.strip()

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is ReelPublicationStatus.PUBLISHED:
            _published_reel_replay_publication(
                reel_history,
                reservation,
                reservation.publication_id,
                release_identity,
                media_id,
            )
            return reservation, False
        if reservation.status not in {
            ReelPublicationStatus.PUBLISHING,
            ReelPublicationStatus.AMBIGUOUS,
        }:
            raise RuntimeError(
                f"Cannot record Reel publish response from {reservation.status.value}"
            )
        if reservation.publish_response_media_id is not None:
            if reservation.publish_response_media_id == media_id:
                return reservation, False
            raise RuntimeError("Reel reservation has conflicting media receipt")
        raw_reservation["publish_response_media_id"] = media_id
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def _published_reel_replay_publication(
    reel_history: ValidatedReelHistory,
    reservation: ReelReservationRecord,
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    media_id: str,
) -> ReelPublicationRecord:
    """Require a PUBLISHED reservation to have one exact durable success record."""
    if (
        reservation.media_id != media_id
        or reservation.publish_response_media_id != media_id
    ):
        raise CorruptedHistoryError(
            "Published Reel reservation has conflicting media identity"
        )
    publication = next(
        (
            record
            for record in reel_history.publications
            if record.id == publication_id
        ),
        None,
    )
    if publication is None:
        raise CorruptedHistoryError("Published Reel reservation has no publication")
    if (
        publication.media_id != media_id
        or normalize_artwork_id(publication.artwork_id)
        != normalize_artwork_id(reservation.artwork_id)
        or publication.release_identity != release_identity
    ):
        raise CorruptedHistoryError(
            "Published Reel reservation has conflicting publication identity"
        )
    return publication


def mark_reel_ambiguous(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    reason: str,
    *,
    now: datetime | None = None,
    reconciliation_result: str | None = None,
    reconciliation_evidence: str | None = None,
) -> ReelReservationRecord:
    """Quarantine a crossed Reel publish boundary without permitting replay."""
    _reel_lifecycle_inputs(publication_id, release_identity)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("A non-empty Reel ambiguity reason is required")
    reason = reason.strip()
    if reconciliation_result is not None and (
        not isinstance(reconciliation_result, str) or not reconciliation_result.strip()
    ):
        raise ValueError("reconciliation_result must be non-empty when supplied")
    if reconciliation_evidence is not None and (
        not isinstance(reconciliation_evidence, str) or not reconciliation_evidence.strip()
    ):
        raise ValueError("reconciliation_evidence must be non-empty when supplied")
    ambiguous_at = _utc_timestamp(now)

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is ReelPublicationStatus.AMBIGUOUS:
            if reservation.ambiguity_reason == reason:
                return reservation, False
            raise RuntimeError("Reel reservation already has conflicting ambiguity")
        if reservation.status is not ReelPublicationStatus.PUBLISHING:
            raise RuntimeError(
                f"Cannot mark Reel reservation ambiguous from {reservation.status.value}"
            )
        raw_reservation["status"] = ReelPublicationStatus.AMBIGUOUS.value
        raw_reservation["ambiguous_at"] = ambiguous_at
        raw_reservation["ambiguity_reason"] = reason
        if reconciliation_result is not None:
            raw_reservation["reconciliation_result"] = reconciliation_result.strip()
            raw_reservation["reconciliation_evidence"] = reconciliation_evidence.strip() if reconciliation_evidence else None
            raw_reservation["last_reconciled_at"] = ambiguous_at
            raw_reservation["reconciliation_attempt_count"] = 1
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def finalize_reel_publication(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    media_id: str,
    *,
    permalink: str | None = None,
    now: datetime | None = None,
    reconciliation_result: str | None = None,
    reconciliation_evidence: str | None = None,
) -> ReelPublicationRecord:
    """Atomically record one proven Reel without touching feed lifecycle state."""
    normalized_publication_id = _reel_lifecycle_inputs(
        publication_id, release_identity
    )
    if not isinstance(media_id, str) or not media_id.strip():
        raise ValueError("A non-empty Instagram media ID is required")
    media_id = media_id.strip()
    posted_at = _utc_timestamp(now)

    def mutation(history, reel_history, reservation, raw_reservation):
        feed_publications = _validated_publications(history)
        _grid_publication_count(history, feed_publications)
        if reservation.status is ReelPublicationStatus.PUBLISHED:
            existing = _published_reel_replay_publication(
                reel_history,
                reservation,
                normalized_publication_id,
                release_identity,
                media_id,
            )
            if permalink is None or existing.permalink == permalink:
                return existing, False
            raise CorruptedHistoryError(
                "Reel finalization conflicts with existing publication identity"
            )
        existing = next(
            (
                publication
                for publication in reel_history.publications
                if publication.id == normalized_publication_id
            ),
            None,
        )
        if existing is not None:
            raise CorruptedHistoryError(
                "Reel finalization conflicts with existing publication identity"
            )

        if reservation.status not in {
            ReelPublicationStatus.PUBLISHING,
            ReelPublicationStatus.AMBIGUOUS,
        }:
            raise RuntimeError(
                f"Cannot finalize Reel publication from {reservation.status.value}"
            )
        if reservation.publish_response_media_id != media_id:
            raise RuntimeError("Reel finalization requires the matching durable receipt")

        feed_ids = {publication["id"] for publication in feed_publications}
        feed_media_ids = {publication["media_id"] for publication in feed_publications}
        if normalized_publication_id in feed_ids or media_id in feed_media_ids:
            raise CorruptedHistoryError(
                "Reel finalization conflicts with feed publication identity"
            )
        if any(publication.media_id == media_id for publication in reel_history.publications):
            raise CorruptedHistoryError(
                "Reel finalization conflicts with existing Reel media identity"
            )

        raw_reservation["status"] = ReelPublicationStatus.PUBLISHED.value
        raw_reservation["media_id"] = media_id
        raw_reservation["publish_response_media_id"] = media_id
        raw_reservation["posted_at"] = posted_at
        raw_reservation.pop("ambiguous_at", None)
        raw_reservation.pop("ambiguity_reason", None)
        if permalink is not None:
            raw_reservation["permalink"] = permalink
        if reconciliation_result is not None:
            raw_reservation["reconciliation_result"] = reconciliation_result
        if reconciliation_evidence is not None:
            raw_reservation["reconciliation_evidence"] = reconciliation_evidence

        publication = ReelPublicationRecord.model_validate(
            {
                "id": normalized_publication_id,
                "artwork_id": reservation.artwork_id,
                "media_id": media_id,
                "posted_at": posted_at,
                "permalink": permalink,
                "release_identity": release_identity,
            }
        )
        history.setdefault("reel_publications", []).append(
            publication.model_dump(mode="json", exclude_none=True)
        )
        history["reel_publication_count"] = reel_history.publication_count + 1
        return publication, True

    result = _conditional_reel_update(publication_id, release_identity, mutation)
    if any(os.environ.get(name, "").strip() for name in publication_state.STATE_VARIABLES[1:]):
        publication_state.synchronize_receipt(normalized_publication_id)
    return result


def record_reel_permalink(
    publication_id: str, media_id: str, permalink: str
) -> ReelPublicationRecord:
    """Idempotently enrich an already-finalized Reel's optional permalink."""
    if not isinstance(publication_id, str):
        raise ValueError("Reel publication ID must be a UUID")
    try:
        normalized_publication_id = str(UUID(publication_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Reel publication ID must be a UUID") from exc
    if not isinstance(media_id, str) or not media_id.strip():
        raise ValueError("A non-empty Instagram media ID is required")
    media_id = media_id.strip()

    history, _ = load_history_with_etag()
    initial_reels = _validated_reel_history(history)
    reservation = next(
        (
            record
            for record in initial_reels.reservations
            if record.publication_id == normalized_publication_id
        ),
        None,
    )
    if reservation is None:
        raise RuntimeError(f"Missing Reel reservation: {normalized_publication_id}")

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is not ReelPublicationStatus.PUBLISHED:
            raise RuntimeError("Reel permalink may only be recorded after PUBLISHED")
        if reservation.media_id != media_id:
            raise RuntimeError("Reel permalink media ID does not match reservation")
        publication = next(
            (
                record
                for record in reel_history.publications
                if record.id == normalized_publication_id
            ),
            None,
        )
        if publication is None:
            raise CorruptedHistoryError("Published Reel reservation has no publication")
        if publication.media_id != media_id:
            raise CorruptedHistoryError("Reel permalink media ID conflicts with publication")
        if reservation.permalink != publication.permalink:
            raise CorruptedHistoryError("Reel reservation/publication permalink mismatch")
        if publication.permalink is not None:
            if publication.permalink == permalink:
                return publication, False
            raise RuntimeError("Reel permalink conflicts with existing permalink")

        updated = publication.model_copy(update={"permalink": permalink})
        raw_reservation["permalink"] = permalink
        raw_publications = history.get("reel_publications")
        if not isinstance(raw_publications, list):
            raise CorruptedHistoryError("reel_publications must be a list")
        raw_publication = next(
            (
                record
                for record in raw_publications
                if isinstance(record, dict) and record.get("id") == normalized_publication_id
            ),
            None,
        )
        if raw_publication is None:
            raise CorruptedHistoryError("Validated Reel publication is not mutable history state")
        raw_publication["permalink"] = permalink
        return updated, True

    return _conditional_reel_update(
        publication_id, reservation.release_identity, mutation
    )


def list_unresolved_reel_reservations(
    *,
    limit: int,
    now: datetime | None = None,
    max_age: timedelta | None = None,
    publication_id: str | None = None,
) -> list[ReelReservationRecord]:
    """Return newest-first unresolved Reel reservations from validated history."""
    if limit < 1:
        raise ValueError("Reel reconciliation limit must be positive")
    reference_time = now or datetime.now(timezone.utc)
    if reference_time.tzinfo is None or reference_time.utcoffset() is None:
        raise ValueError("Reconciliation time must be timezone-aware")
    reference_time = reference_time.astimezone(timezone.utc)
    if publication_id is not None:
        try:
            publication_id = str(UUID(publication_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("Reel publication ID must be a UUID") from exc

    history, _ = load_history_with_etag()
    reel_history = _validated_reel_history(history)
    unresolved = [
        reservation
        for reservation in reel_history.reservations
        if reservation.status
        in {
            ReelPublicationStatus.PENDING,
            ReelPublicationStatus.PUBLISHING,
            ReelPublicationStatus.AMBIGUOUS,
        }
        and (publication_id is None or reservation.publication_id == publication_id)
    ]

    def lifecycle_time(reservation: ReelReservationRecord) -> datetime:
        value = (
            reservation.publish_started_at
            or reservation.ambiguous_at
            or reservation.reserved_at
        )
        parsed = _parse_reserved_at(value)
        if parsed is None:
            raise CorruptedHistoryError("Reel reservation lifecycle timestamp is invalid")
        return parsed

    unresolved.sort(key=lifecycle_time, reverse=True)
    if max_age is not None:
        unresolved = [
            reservation
            for reservation in unresolved
            if reservation.status is ReelPublicationStatus.AMBIGUOUS
            or reference_time - lifecycle_time(reservation) <= max_age
        ]
    return unresolved[:limit]


def expire_reel_before_media_publish(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    *,
    reason: str,
    expected_status: ReelPublicationStatus,
    expected_container_id: str | None = None,
    now: datetime | None = None,
) -> ReelReservationRecord:
    """Atomically expire proven pre-Meta work and enqueue only its Reel prefix."""
    _reel_lifecycle_inputs(publication_id, release_identity)
    if expected_status not in {
        ReelPublicationStatus.PENDING,
        ReelPublicationStatus.PUBLISHING,
    }:
        raise ValueError("Only PENDING or PUBLISHING Reel work may expire pre-Meta")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Reel expiration reason must be non-empty")
    if expected_status is ReelPublicationStatus.PUBLISHING and (
        not isinstance(expected_container_id, str) or not expected_container_id.strip()
    ):
        raise ValueError("PUBLISHING expiry requires the exact durable container ID")
    if expected_status is ReelPublicationStatus.PENDING and expected_container_id is not None:
        raise ValueError("PENDING expiry must not include a container ID")
    expired_at = _utc_timestamp(now)
    normalized_reason = reason.strip()

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status is not expected_status:
            raise RuntimeError(
                f"Cannot expire Reel reservation from {reservation.status.value}"
            )
        if expected_status is ReelPublicationStatus.PUBLISHING and (
            reservation.container_id != expected_container_id.strip()
        ):
            raise RuntimeError("Reel expiry container ID does not match durable boundary")
        if reservation.publish_response_media_id is not None:
            raise RuntimeError("Cannot expire Reel reservation with a durable publish receipt")
        raw_reservation["status"] = ReelPublicationStatus.EXPIRED.value
        raw_reservation["expired_at"] = expired_at
        raw_reservation["expiration_reason"] = normalized_reason
        queue = history.setdefault("reel_staging_cleanup_queue", [])
        if not isinstance(queue, list):
            raise CorruptedHistoryError("reel_staging_cleanup_queue must be a list")
        if not any(
            isinstance(entry, dict)
            and entry.get("publication_id") == reservation.publication_id
            for entry in queue
        ):
            queue.append(
                {
                    "publication_id": reservation.publication_id,
                    "eligible_at": expired_at,
                    "reason": normalized_reason,
                }
            )
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def record_reel_reconciliation_evidence(
    publication_id: str,
    release_identity: ReelReleaseIdentity,
    *,
    result: str,
    evidence: str,
    now: datetime | None = None,
) -> ReelReservationRecord:
    """Append bounded reconciliation evidence without reopening lifecycle state."""
    _reel_lifecycle_inputs(publication_id, release_identity)
    if not isinstance(result, str) or not result.strip():
        raise ValueError("Reel reconciliation result must be non-empty")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("Reel reconciliation evidence must be non-empty")
    reconciled_at = _utc_timestamp(now)

    def mutation(history, reel_history, reservation, raw_reservation):
        if reservation.status not in {
            ReelPublicationStatus.PENDING,
            ReelPublicationStatus.PUBLISHING,
            ReelPublicationStatus.AMBIGUOUS,
        }:
            raise RuntimeError("Only unresolved Reel reservations may be reconciled")
        raw_reservation["last_reconciled_at"] = reconciled_at
        raw_reservation["reconciliation_attempt_count"] = (
            reservation.reconciliation_attempt_count or 0
        ) + 1
        raw_reservation["reconciliation_result"] = result.strip()
        raw_reservation["reconciliation_evidence"] = evidence.strip()
        return ReelReservationRecord.model_validate(raw_reservation), True

    return _conditional_reel_update(publication_id, release_identity, mutation)


def list_reel_staging_cleanup_publication_ids(*, limit: int) -> list[str]:
    """Return only expired Reel cleanup prefixes; active or published state wins."""
    if limit < 1:
        raise ValueError("Reel staging cleanup limit must be positive")
    history, _ = load_history_with_etag()
    reel_history = _validated_reel_history(history)
    publications = {publication.id for publication in reel_history.publications}
    reservation_statuses = {
        reservation.publication_id: reservation.status
        for reservation in reel_history.reservations
    }
    return [
        entry.publication_id
        for entry in reel_history.cleanup_queue
        if entry.publication_id not in publications
        and reservation_statuses.get(entry.publication_id) is ReelPublicationStatus.EXPIRED
    ][:limit]


def acknowledge_reel_staging_cleanup(publication_id: str) -> bool:
    """CAS-remove one completed Reel cleanup entry without touching feed queues."""
    try:
        normalized_publication_id = str(UUID(publication_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Reel publication ID must be a UUID") from exc
    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        try:
            reel_history = _validated_reel_history(history)
            if not any(
                entry.publication_id == normalized_publication_id
                for entry in reel_history.cleanup_queue
            ):
                return False
            queue = history.get("reel_staging_cleanup_queue")
            if not isinstance(queue, list):
                raise CorruptedHistoryError("reel_staging_cleanup_queue must be a list")
            history["reel_staging_cleanup_queue"] = [
                entry
                for entry in queue
                if not isinstance(entry, dict)
                or entry.get("publication_id") != normalized_publication_id
            ]
            _validated_reel_history(history)
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        return True
    raise AssertionError("unreachable")
