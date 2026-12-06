"""Strict validation of durable publication history documents."""

from pydantic import ValidationError
from typing import Any, Dict, Mapping
from src.models import (
    PublicationRecord,
    ReelCleanupQueueEntry,
    ReelPublicationRecord,
    ReelPublicationStatus,
    ReelReservationRecord,
    ValidatedReelHistory,
    normalize_artwork_id,
)
from src import r2_media
from src.history.common import (
    CorruptedHistoryError,
    PublicationStatus,
    REEL_HISTORY_KEYS,
    STAGING_MEDIA_CLEANUP_QUEUE_KEY,
    _parse_reserved_at,
)


def _validated_publications(history: Dict[str, Any]) -> list[Dict[str, Any]]:
    """Return validated forward-only publication records; absent means legacy."""
    if "publications" not in history:
        return []
    publications = history["publications"]
    if not isinstance(publications, list):
        raise CorruptedHistoryError("History publications must be a list")

    seen_ids: set[str] = set()
    seen_media_ids: set[str] = set()
    for index, publication in enumerate(publications):
        if not isinstance(publication, dict):
            raise CorruptedHistoryError(
                f"History publication at index {index} must be an object"
            )
        try:
            validated = PublicationRecord.model_validate(publication)
        except ValidationError as exc:
            raise CorruptedHistoryError(
                f"Malformed history publication at index {index}"
            ) from exc
        if validated.id in seen_ids:
            raise CorruptedHistoryError(f"Duplicate publication ID: {validated.id}")
        if validated.media_id in seen_media_ids:
            raise CorruptedHistoryError(
                f"Duplicate publication media ID: {validated.media_id}"
            )
        seen_ids.add(validated.id)
        seen_media_ids.add(validated.media_id)
    return publications


def _grid_publication_count(
    history: Dict[str, Any], publications: list[Dict[str, Any]]
) -> int:
    """Read the forward-only grid counter without inferring legacy rows."""
    if "grid_publication_count" not in history:
        if publications:
            raise CorruptedHistoryError(
                "Publication history is missing grid_publication_count"
            )
        return 0
    count = history["grid_publication_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise CorruptedHistoryError(
            "grid_publication_count must be a non-negative integer"
        )
    if count != len(publications):
        raise CorruptedHistoryError(
            "grid_publication_count must equal the number of publications"
        )
    return count


def _validated_reel_history(history: Mapping[str, Any]) -> ValidatedReelHistory:
    """Validate additive Reel state without adding defaults to legacy history."""
    if not any(key in history for key in REEL_HISTORY_KEYS):
        return ValidatedReelHistory((), (), 0, ())

    def records_for(key: str, model: Any) -> tuple[Any, ...]:
        value = history.get(key, [])
        if not isinstance(value, list):
            raise CorruptedHistoryError(f"{key} must be a list")
        records = []
        for index, item in enumerate(value):
            if not isinstance(item, Mapping):
                raise CorruptedHistoryError(f"{key} entry {index} must be an object")
            try:
                records.append(model.model_validate(item))
            except ValidationError as exc:
                raise CorruptedHistoryError(
                    f"Malformed {key} entry {index}: {exc}"
                ) from exc
        return tuple(records)

    reservations = records_for("reel_reservations", ReelReservationRecord)
    publications = records_for("reel_publications", ReelPublicationRecord)
    cleanup_queue = records_for("reel_staging_cleanup_queue", ReelCleanupQueueEntry)

    count = history.get("reel_publication_count", 0)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise CorruptedHistoryError("reel_publication_count must be a non-negative integer")
    if publications and "reel_publication_count" not in history:
        raise CorruptedHistoryError("reel_publication_count is required for Reel publications")
    if count != len(publications):
        raise CorruptedHistoryError(
            "reel_publication_count must equal the number of reel_publications"
        )

    reservation_ids: set[str] = set()
    reservations_by_id: dict[str, ReelReservationRecord] = {}
    for reservation in reservations:
        if reservation.publication_id in reservation_ids:
            raise CorruptedHistoryError(
                f"Duplicate Reel reservation ID: {reservation.publication_id}"
            )
        reservation_ids.add(reservation.publication_id)
        reservations_by_id[reservation.publication_id] = reservation

    publication_ids: set[str] = set()
    media_ids: set[str] = set()
    for publication in publications:
        if publication.id in publication_ids:
            raise CorruptedHistoryError(f"Duplicate Reel publication ID: {publication.id}")
        if publication.media_id in media_ids:
            raise CorruptedHistoryError(
                f"Duplicate Reel publication media ID: {publication.media_id}"
            )
        publication_ids.add(publication.id)
        media_ids.add(publication.media_id)
        reservation = reservations_by_id.get(publication.id)
        if reservation is not None and (
            reservation.status is not ReelPublicationStatus.PUBLISHED
            or normalize_artwork_id(reservation.artwork_id)
            != normalize_artwork_id(publication.artwork_id)
            or reservation.release_identity != publication.release_identity
            or reservation.media_id != publication.media_id
        ):
            raise CorruptedHistoryError(
                f"Reel reservation/publication identity mismatch: {publication.id}"
            )

    queue_ids: set[str] = set()
    for entry in cleanup_queue:
        if entry.publication_id in queue_ids:
            raise CorruptedHistoryError(
                f"Duplicate Reel cleanup publication: {entry.publication_id}"
            )
        queue_ids.add(entry.publication_id)

    # Existing feed validation is intentionally unchanged; it is only invoked
    # when additive Reel state needs cross-format collision validation.
    feed_publications = _validated_publications(history)
    feed_ids = {publication["id"] for publication in feed_publications}
    feed_media_ids = {publication["media_id"] for publication in feed_publications}
    if publication_ids & feed_ids:
        raise CorruptedHistoryError("Reel publication ID conflicts with feed publication")
    if media_ids & feed_media_ids:
        raise CorruptedHistoryError("Reel publication media ID conflicts with feed publication")

    return ValidatedReelHistory(reservations, publications, count, cleanup_queue)


def validate_carousel_history_for_production(history: Any) -> None:
    """Check feed locks and publication indexes before a production mutation."""
    if not isinstance(history, dict) or not isinstance(history.get("posted_artworks"), list):
        raise CorruptedHistoryError("History posted_artworks must be a list")

    active_ids: set[str] = set()
    valid_statuses = {status.value for status in PublicationStatus}
    for index, item in enumerate(history["posted_artworks"]):
        if not isinstance(item, dict):
            raise CorruptedHistoryError(f"History artwork at index {index} must be an object")
        artwork_id = item.get("id")
        if not isinstance(artwork_id, str) or not artwork_id or artwork_id != artwork_id.strip():
            raise CorruptedHistoryError(f"History artwork at index {index} has invalid id")
        status = item.get("status")
        if status is not None and status not in valid_statuses:
            raise CorruptedHistoryError(f"History artwork at index {index} has invalid status")
        if status == PublicationStatus.PENDING.value and _parse_reserved_at(item.get("reserved_at")) is None:
            raise CorruptedHistoryError(f"History artwork at index {index} has no valid reservation time")
        if status == PublicationStatus.PUBLISHING.value and (
            not isinstance(item.get("container_id"), str)
            or not item["container_id"]
            or _parse_reserved_at(item.get("publish_started_at", item.get("publishing_at"))) is None
        ):
            raise CorruptedHistoryError(f"History artwork at index {index} has incomplete publish boundary")
        if status != PublicationStatus.EXPIRED.value:
            canonical_id = normalize_artwork_id(artwork_id)
            if canonical_id in active_ids:
                raise CorruptedHistoryError(f"Duplicate protected artwork ID: {canonical_id}")
            active_ids.add(canonical_id)

    publications = _validated_publications(history)
    _grid_publication_count(history, publications)
    _validated_staging_media_cleanup_queue(history)
    _validated_reel_history(history)


def _validated_staging_media_cleanup_queue(
    history: Dict[str, Any],
) -> list[Dict[str, str]]:
    value = history.get(STAGING_MEDIA_CLEANUP_QUEUE_KEY, [])
    if not isinstance(value, list):
        raise CorruptedHistoryError("Staging-media cleanup queue must be a list")
    validated: list[Dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise CorruptedHistoryError(
                f"Staging-media cleanup entry {index} must be an object"
            )
        publication_id = entry.get("publication_id")
        eligible_at = entry.get("eligible_at")
        reason = entry.get("reason")
        if (
            not r2_media.is_valid_publication_id(publication_id)
            or _parse_reserved_at(eligible_at) is None
            or not isinstance(reason, str)
            or not reason
        ):
            raise CorruptedHistoryError(
                f"Malformed staging-media cleanup entry at index {index}"
            )
        if publication_id in seen:
            raise CorruptedHistoryError(
                f"Duplicate staging-media cleanup publication: {publication_id}"
            )
        seen.add(publication_id)
        validated.append(entry)
    return validated
