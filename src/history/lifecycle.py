"""Feed publication lifecycle transitions and final publication confirmation."""

import copy
import random
import uuid
from datetime import datetime, timezone
from pydantic import ValidationError
from typing import Any, Callable, Dict, Iterable, Sequence
from src.models import (
    CarouselExperimentMetadata,
    FeedEditorialMetadata,
    PublicationRecord,
    normalize_artwork_id,
)
from src import publication_state
from src.production_authorization import ProductionAuthorization, ProductionAuthorizationError
from src.history.common import (
    ConcurrentWriteError,
    CorruptedHistoryError,
    GRID_COLOR_TONES,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    MAX_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_FEATURED_WORKS,
    PUBLICATION_TYPES,
    PublicationStatus,
    _set_status,
    _uniform_status,
    _utc_timestamp,
    logger,
)
from src.history.validation import (
    _grid_publication_count,
    _validated_publications,
)
from src.history.storage import (
    _conditional_publication_update,
    _enqueue_staging_media_cleanup,
    _restore_history_snapshot_in_place,
    _upload_history,
    load_history_with_etag,
)


def start_publication_attempt(
    artwork_ids: Iterable[str],
    container_id: str,
    child_container_ids: Sequence[str] = (),
    *,
    expected_publication_id: str | None = None,
    authorization: ProductionAuthorization | None = None,
) -> int:
    """Persist the irreversible boundary and its container evidence atomically."""
    if not isinstance(container_id, str) or not container_id:
        raise ValueError("A non-empty parent/creation container ID is required")
    children = tuple(child_container_ids)
    if any(not isinstance(value, str) or not value for value in children):
        raise ValueError("Child container IDs must be non-empty strings")
    started_at = _utc_timestamp()

    def mutation(publication_id, records):
        existing_status = _uniform_status(records)
        if existing_status is PublicationStatus.PUBLISHING:
            if authorization is not None and authorization.is_scheduled_feed:
                raise ProductionAuthorizationError("SCHEDULE_PUBLISH_BOUNDARY_ALREADY_CONSUMED")
            existing_containers = {record.get("container_id") for record in records}
            existing_children = {
                tuple(record.get("child_container_ids", ())) for record in records
            }
            if existing_containers == {container_id} and existing_children == {children}:
                return len(records), False
            raise RuntimeError(
                "Publication unit is already crossing a different publish boundary"
            )
        current = _set_status(records, PublicationStatus.PUBLISHING)
        for record in records:
            record["container_id"] = container_id
            record["publish_started_at"] = started_at
            record["publishing_at"] = started_at
            if children:
                record["child_container_ids"] = list(children)
        logger.info(
            "publication_transition publication_id=%s from=%s to=PUBLISHING container_id=%s",
            publication_id,
            current.value,
            container_id,
        )
        return len(records), True

    def schedule_boundary(history, publication_id, records):
        from src.feed_schedule import before_publish_in_history
        before_publish_in_history(history, publication_id, authorization, datetime.now(timezone.utc))

    return _conditional_publication_update(
        artwork_ids, mutation, expected_publication_id=expected_publication_id,
        before_mutation=schedule_boundary,
    )


def mark_artworks_ambiguous(
    artwork_ids: Iterable[str], ambiguity_reason: str = "uncertain_media_publish_result",
    *, expected_publication_id: str | None = None,
) -> int:
    """Quarantine a whole publication unit after an unprovable publish result."""
    ambiguous_at = _utc_timestamp()

    def mutation(publication_id, records):
        current = _uniform_status(records)
        if current is PublicationStatus.PUBLISHED:
            return 0, False
        if current is PublicationStatus.AMBIGUOUS:
            return 0, False
        previous = _set_status(records, PublicationStatus.AMBIGUOUS)
        for record in records:
            record["ambiguous_at"] = ambiguous_at
            record["ambiguity_reason"] = ambiguity_reason
        logger.error(
            "publication_transition publication_id=%s from=%s to=AMBIGUOUS reason=%s",
            publication_id,
            previous.value,
            ambiguity_reason,
        )
        return len(records), True

    return _conditional_publication_update(
        artwork_ids, mutation, expected_publication_id=expected_publication_id
    )


def mark_artwork_ambiguous(
    artwork_id: str, ambiguity_reason: str = "uncertain_media_publish_result"
) -> int:
    """Mark one reserved artwork AMBIGUOUS; see mark_artworks_ambiguous."""
    return mark_artworks_ambiguous([artwork_id], ambiguity_reason)


def mark_artworks_publishing(artwork_ids: Iterable[str]) -> int:
    """Compatibility transition for pre-container callers.

    Production publishing uses :func:`start_publication_attempt`, which also
    persists the creation container immediately before ``media_publish``.
    """
    started_at = _utc_timestamp()

    def mutation(publication_id, records):
        current = _set_status(records, PublicationStatus.PUBLISHING)
        for record in records:
            record["publish_started_at"] = started_at
            record["publishing_at"] = started_at
        logger.info(
            "publication_transition publication_id=%s from=%s to=PUBLISHING container_id=unknown",
            publication_id,
            current.value,
        )
        return len(records), True

    return _conditional_publication_update(artwork_ids, mutation)


def mark_artworks_pending(artwork_ids: Iterable[str]) -> int:
    """Rollback only a legacy pre-container lock where no publish could start."""

    def mutation(publication_id, records):
        if _uniform_status(records) is not PublicationStatus.PUBLISHING:
            return 0, False
        if any(record.get("container_id") for record in records):
            raise RuntimeError("A container-backed PUBLISHING unit cannot return to PENDING")
        for record in records:
            record["status"] = PublicationStatus.PENDING.value
            record.pop("publish_started_at", None)
            record.pop("publishing_at", None)
        logger.info(
            "publication_transition publication_id=%s from=PUBLISHING to=PENDING pre_boundary=true",
            publication_id,
        )
        return len(records), True

    return _conditional_publication_update(artwork_ids, mutation)


def mark_publication_not_published(
    artwork_ids: Iterable[str], reason: str, *, authoritative: bool = False,
    expected_publication_id: str | None = None,
) -> int:
    """Release a whole unit only after conclusive non-publication evidence."""
    expired_at = _utc_timestamp()

    def mutation(publication_id, records):
        current = _set_status(
            records, PublicationStatus.EXPIRED, authoritative=authoritative
        )
        for record in records:
            record["expired_at"] = expired_at
            record["expiration_reason"] = reason
        logger.info(
            "publication_transition publication_id=%s from=%s to=EXPIRED reason=%s",
            publication_id,
            current.value,
            reason,
        )
        return len(records), True

    def queue_cleanup(history, publication_id, records):
        if authoritative:
            _enqueue_staging_media_cleanup(
                history,
                publication_id,
                records,
                eligible_at=expired_at,
                reason=reason,
            )

    return _conditional_publication_update(
        artwork_ids, mutation, history_mutation=queue_cleanup,
        expected_publication_id=expected_publication_id,
    )


def record_publish_response(
    artwork_ids: Iterable[str], media_id: str, *,
    expected_publication_id: str | None = None,
) -> int:
    """Durably retain the authoritative media ID before final confirmation."""
    if not isinstance(media_id, str) or not media_id:
        raise ValueError("A non-empty Instagram media ID is required")

    def mutation(publication_id, records):
        status = _uniform_status(records)
        if status not in {
            PublicationStatus.PUBLISHING,
            PublicationStatus.AMBIGUOUS,
            PublicationStatus.PUBLISHED,
        }:
            raise RuntimeError(f"Cannot record publish response from {status.value}")
        if all(record.get("publish_response_media_id") == media_id for record in records):
            return 0, False
        if any(record.get("publish_response_media_id") not in (None, media_id)
               for record in records):
            raise RuntimeError("Publication has a conflicting media receipt")
        for record in records:
            record["publish_response_media_id"] = media_id
        logger.info(
            "publication_response_recorded publication_id=%s media_id=%s",
            publication_id,
            media_id,
        )
        return len(records), True

    return _conditional_publication_update(
        artwork_ids, mutation, expected_publication_id=expected_publication_id
    )


def _finalize_publication_history(
    history: Dict[str, Any],
    canonical_ids: list[str],
    media_id: str,
    publication_type: str,
    publication_id: str | None,
    theme: str | None,
    content_type: str | None,
    permalink: str | None = None,
    *,
    allowed_statuses: frozenset[PublicationStatus] = frozenset(
        {PublicationStatus.PUBLISHING}
    ),
) -> tuple[Dict[str, Any], bool]:
    """Validate and mutate one loaded history snapshot for finalization."""
    publications = _validated_publications(history)
    grid_count = _grid_publication_count(history, publications)
    records_by_id: Dict[str, list[Dict[str, Any]]] = {}
    for item in history.get("posted_artworks", []):
        artwork_id = item.get("id") if isinstance(item, dict) else None
        if isinstance(artwork_id, str):
            records_by_id.setdefault(normalize_artwork_id(artwork_id), []).append(item)

    missing_ids = set(canonical_ids).difference(records_by_id)
    if missing_ids:
        raise RuntimeError(
            "Could not find reservation(s) to finalize: "
            + ", ".join(sorted(missing_ids))
        )
    duplicate_records = [
        artwork_id
        for artwork_id in canonical_ids
        if len(records_by_id[artwork_id]) != 1
    ]
    if duplicate_records:
        raise CorruptedHistoryError(
            "History contains duplicate artwork records: "
            + ", ".join(sorted(duplicate_records))
        )
    target_records = [records_by_id[artwork_id][0] for artwork_id in canonical_ids]

    stored_publication_ids = {
        item.get("publication_id")
        for item in target_records
        if isinstance(item.get("publication_id"), str) and item.get("publication_id")
    }
    if publication_id is None:
        if len(stored_publication_ids) > 1:
            raise CorruptedHistoryError("Target artworks belong to different publications")
        stable_publication_id = next(iter(stored_publication_ids), str(uuid.uuid4()))
    else:
        stable_publication_id = publication_id.strip()
        if not stable_publication_id:
            raise ValueError("Publication ID must not be empty")
    if stored_publication_ids and stored_publication_ids != {stable_publication_id}:
        raise RuntimeError("Target artwork reservation does not belong to this publication")
    if stored_publication_ids:
        if any(
            item.get("publication_id") != stable_publication_id
            for item in target_records
        ):
            raise CorruptedHistoryError("Only some target artworks carry the publication ID")
        stored_group = [
            item
            for records in records_by_id.values()
            for item in records
            if item.get("publication_id") == stable_publication_id
        ]
        stored_group_ids = [normalize_artwork_id(item["id"]) for item in stored_group]
        if (
            len(stored_group_ids) != len(set(stored_group_ids))
            or stored_group_ids != canonical_ids
        ):
            raise RuntimeError(
                "Finalization artwork IDs do not match the complete reservation group"
            )
        if any(
            str(item.get("publication_type", "")).casefold()
            != publication_type
            for item in stored_group
        ):
            raise RuntimeError(
                "Stored reservation publication type does not match finalization"
            )

    role_records = [record for record in target_records if record.get("publication_role")]
    experiment_metadata: dict[str, Any] = {}
    if publication_type == "single" and len(target_records) == 1:
        raw_single_metadata = target_records[0].get("publication_metadata")
        if raw_single_metadata is not None:
            try:
                experiment_metadata = FeedEditorialMetadata.model_validate(raw_single_metadata).model_dump(exclude_none=True)
            except ValidationError as error:
                raise CorruptedHistoryError("Single reservation has malformed editorial metadata") from error
    if role_records:
        if publication_type != "carousel":
            raise RuntimeError("Role-bearing reservation must finalize as carousel")
        cover_records = [
            record for record in role_records if record.get("publication_role") == "COVER"
        ]
        featured = [
            record
            for record in role_records
            if record.get("publication_role") == "FEATURED"
        ]
        is_distinct_cover = (
            len(cover_records) == 1
            and len(featured) == len(target_records) - 1
            and len(role_records) == len(target_records)
        )
        is_composite_cover = (
            len(cover_records) == 0
            and len(featured) == len(target_records)
            and all(record.get("cover_artwork_id") is None for record in featured)
        )
        if not (is_distinct_cover or is_composite_cover):
            raise RuntimeError("Carousel reservation requires exactly one cover role or composite-cover featured roles")
        if {record.get("featured_position") for record in featured} != set(
            range(1, len(featured) + 1)
        ):
            raise RuntimeError("Carousel featured role/order mismatch")
        meta_record = (
            cover_records[0]
            if cover_records
            else next(
                (record for record in featured if record.get("featured_position") == 1),
                featured[0],
            )
        )
        if theme is None and isinstance(meta_record.get("theme_id"), str):
            theme = meta_record["theme_id"]
        if content_type is None:
            content_type = "CAROUSEL"
        raw_metadata = next(
            (
                record.get("publication_metadata")
                for record in (meta_record, *featured)
                if record.get("publication_metadata") is not None
            ),
            None,
        )
        if raw_metadata is not None:
            try:
                validated_metadata = CarouselExperimentMetadata.model_validate(
                    raw_metadata
                )
            except ValidationError as error:
                raise CorruptedHistoryError(
                    "Carousel reservation has malformed experiment metadata"
                ) from error
            if validated_metadata.featured_count != len(featured):
                raise CorruptedHistoryError(
                    "Carousel experiment metadata does not match reserved roles"
                )
            experiment_metadata = validated_metadata.model_dump(exclude_none=True)

    if content_type is None and publication_type == "single":
        stored_types = {
            item.get("content_type")
            for item in target_records
            if item.get("content_type")
        }
        if len(stored_types) == 1:
            content_type = next(iter(stored_types))

    existing_publication = next(
        (
            publication
            for publication in publications
            if publication["id"] == stable_publication_id
        ),
        None,
    )
    if existing_publication is not None:
        expected_core = {
            "id": stable_publication_id,
            "type": publication_type,
            "media_id": media_id,
            "artwork_ids": canonical_ids,
        }
        if any(
            existing_publication.get(key) != value
            for key, value in expected_core.items()
        ):
            raise CorruptedHistoryError(
                f"Conflicting publication ID: {stable_publication_id}"
            )
        if existing_publication.get("theme") != theme:
            raise CorruptedHistoryError(
                f"Conflicting publication theme: {stable_publication_id}"
            )
        if existing_publication.get("content_type") != content_type:
            raise CorruptedHistoryError(
                f"Conflicting publication content type: {stable_publication_id}"
            )
        if any(
            str(item.get("status", "")).upper() != "PUBLISHED"
            or item.get("media_id") != media_id
            or item.get("publication_id") != stable_publication_id
            for item in target_records
        ):
            raise CorruptedHistoryError(
                f"Publication artwork state is inconsistent: {stable_publication_id}"
            )
        if permalink is not None:
            existing_permalink = existing_publication.get("permalink")
            if existing_permalink is None:
                PublicationRecord.model_validate(
                    {**existing_publication, "permalink": permalink}
                )
                for item in target_records:
                    artwork_permalink = item.get("permalink")
                    if artwork_permalink is not None and artwork_permalink != permalink:
                        raise CorruptedHistoryError(
                            f"Conflicting publication permalink: {stable_publication_id}"
                        )
                existing_publication["permalink"] = permalink
                for item in target_records:
                    item["permalink"] = permalink
                return existing_publication, True
            if existing_permalink != permalink:
                raise CorruptedHistoryError(
                    f"Conflicting publication permalink: {stable_publication_id}"
                )
        return existing_publication, False

    if any(publication["media_id"] == media_id for publication in publications):
        raise CorruptedHistoryError(
            f"Instagram media ID already belongs to another publication: {media_id}"
        )
    invalid_states = {
        artwork_id: str(record.get("status", "")).upper() or "missing"
        for artwork_id, record in zip(canonical_ids, target_records)
        if str(record.get("status", "")).upper()
        not in {status.value for status in allowed_statuses}
    }
    if invalid_states:
        details = ", ".join(
            f"{artwork_id}={status}"
            for artwork_id, status in sorted(invalid_states.items())
        )
        raise RuntimeError(f"Cannot finalize reservation(s): {details}")
    if any(item.get("publish_response_media_id") not in (None, media_id)
           for item in target_records):
        raise CorruptedHistoryError(
            "Finalization media ID conflicts with the durable publish response"
        )

    posted_at = _utc_timestamp()
    publication = PublicationRecord(
        id=stable_publication_id,
        type=publication_type,
        media_id=media_id,
        artwork_ids=canonical_ids,
        posted_at=posted_at,
        theme=theme,
        content_type=content_type,
        permalink=permalink,
        **experiment_metadata,
    ).model_dump(exclude_none=True)
    for item in target_records:
        item["status"] = PublicationStatus.PUBLISHED.value
        item["media_id"] = media_id
        item["publish_response_media_id"] = media_id
        item["posted_at"] = posted_at
        item["publication_id"] = stable_publication_id
        item["publication_type"] = publication_type
        if permalink is not None:
            item["permalink"] = permalink

    history.setdefault("publications", []).append(publication)
    new_grid_count = grid_count + 1
    history["grid_publication_count"] = new_grid_count
    current_tone = history.get("active_color_tone")
    if not isinstance(current_tone, str) or not current_tone.strip():
        current_tone = "warm"
    if new_grid_count % 3 == 0:
        current_tone = random.choice(
            [tone for tone in GRID_COLOR_TONES if tone != current_tone]
        )
    history["active_color_tone"] = current_tone
    return publication, True


def confirm_artworks_and_record_publication(
    artwork_ids: Iterable[str],
    media_id: str,
    publication_type: str,
    publication_id: str | None = None,
    theme: str | None = None,
    content_type: str | None = None,
    permalink: str | None = None,
) -> Dict[str, Any]:
    """Confirm lifecycle rows and append one publication in one bounded CAS."""
    canonical_ids = [normalize_artwork_id(value) for value in artwork_ids]
    if not canonical_ids:
        raise ValueError("At least one artwork ID is required")
    if len(canonical_ids) != len(set(canonical_ids)):
        raise ValueError("Publication artwork IDs must be unique")
    if publication_type not in PUBLICATION_TYPES:
        raise ValueError(f"Unsupported publication type: {publication_type}")
    if not isinstance(media_id, str) or not media_id.strip():
        raise ValueError("Instagram media ID must not be empty")
    media_id = media_id.strip()

    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        if "_safety_state" in history and not publication_id:
            raise publication_state.StateValidationError(
                "Live finalization requires its reservation ID"
            )
        original_history = copy.deepcopy(history)
        publication, changed = _finalize_publication_history(
            history,
            canonical_ids,
            media_id,
            publication_type,
            publication_id,
            theme,
            content_type,
            permalink,
        )
        if not changed:
            if "_safety_state" in history:
                publication_state.synchronize_receipt(publication["id"])
            return publication
        try:
            _upload_history(history, etag)
        except ConcurrentWriteError:
            _restore_history_snapshot_in_place(history, original_history)
            if attempt == HISTORY_CONDITIONAL_WRITE_ATTEMPTS:
                raise
            logger.warning(
                "publication_finalization_conflict publication_id=%s retry=%s/%s",
                publication_id or publication["id"],
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        if "_safety_state" in history:
            publication_state.synchronize_receipt(publication["id"])
        return publication
    raise AssertionError("unreachable")


def confirm_publication(
    artwork_ids: Iterable[str],
    media_id: str | None,
    *,
    authoritative: bool = False,
    reconciliation_evidence: str | None = None,
    record_validator: Callable[[Sequence[Dict[str, Any]]], None] | None = None,
) -> int:
    """Atomically confirm one single or carousel publication unit."""
    posted_at = _utc_timestamp()

    def mutation(publication_id, records):
        if record_validator is not None:
            record_validator(records)
        status = _uniform_status(records)
        if status is PublicationStatus.PUBLISHED:
            return 0, False
        if status not in {PublicationStatus.PUBLISHING, PublicationStatus.AMBIGUOUS}:
            raise RuntimeError(f"Cannot confirm publication from {status.value}")
        if not authoritative and not media_id:
            raise RuntimeError("A media ID is required for response-based confirmation")
        previous = _set_status(records, PublicationStatus.PUBLISHED)
        for record in records:
            if media_id:
                record["media_id"] = media_id
                record["publish_response_media_id"] = media_id
            record["posted_at"] = posted_at
            if reconciliation_evidence:
                record["last_reconciled_at"] = posted_at
                record["reconciliation_evidence"] = reconciliation_evidence
                record["reconciliation_attempt_count"] = int(
                    record.get("reconciliation_attempt_count", 0)
                ) + 1
        logger.info(
            "publication_transition publication_id=%s from=%s to=PUBLISHED evidence=%s",
            publication_id,
            previous.value,
            reconciliation_evidence or "media_publish_response",
        )
        return len(records), True

    return _conditional_publication_update(artwork_ids, mutation)

def confirm_artwork(artwork_id: str, media_id: str):
    """Finalize a normal single publish and create its additive index row."""
    return confirm_artworks_and_record_publication(
        [artwork_id], media_id, "single"
    )


def confirm_carousel_publication(
    cover_artwork_id: str | None,
    featured_artwork_ids: Sequence[str],
    media_id: str,
    *,
    permalink: str | None = None,
    publication_id: str | None = None,
) -> int:
    """Finalize all variable-length role-bearing carousel records atomically."""
    featured_ids = [normalize_artwork_id(artwork_id) for artwork_id in featured_artwork_ids]
    if cover_artwork_id is not None:
        cover_id = normalize_artwork_id(cover_artwork_id)
        expected_ids = {cover_id, *featured_ids}
        if (
            not MIN_RESERVED_FEATURED_WORKS <= len(featured_ids) <= MAX_RESERVED_FEATURED_WORKS
            or len(expected_ids) != len(featured_ids) + 1
        ):
            raise ValueError(
                "Carousel finalization requires one cover and between "
                f"{MIN_RESERVED_FEATURED_WORKS} and {MAX_RESERVED_FEATURED_WORKS} distinct featured artworks"
            )
        all_ids = [cover_id, *featured_ids]
    else:
        if (
            not MIN_RESERVED_FEATURED_WORKS <= len(featured_ids) <= MAX_RESERVED_FEATURED_WORKS
            or len(set(featured_ids)) != len(featured_ids)
        ):
            raise ValueError(
                "Composite-cover carousel finalization requires between "
                f"{MIN_RESERVED_FEATURED_WORKS} and {MAX_RESERVED_FEATURED_WORKS} distinct featured artworks"
            )
        all_ids = list(featured_ids)

    finalization_kwargs = {"permalink": permalink} if permalink is not None else {}
    if publication_id is not None:
        finalization_kwargs["publication_id"] = publication_id
    publication = confirm_artworks_and_record_publication(
        all_ids, media_id, "carousel", **finalization_kwargs
    )
    return len(publication["artwork_ids"])
