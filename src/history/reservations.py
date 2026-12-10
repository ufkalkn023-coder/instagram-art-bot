"""Feed artwork and carousel reservations and stale-reservation recovery."""

import copy
import uuid
from datetime import datetime, timezone
from pydantic import ValidationError
from typing import Any, Dict, Iterable, Mapping, Sequence
from src.carousel_themes import CarouselFormat, ThemeFamily
from src.models import (
    CarouselExperimentMetadata,
    FeedEditorialMetadata,
    normalize_artwork_id,
)
from src.production_authorization import ProductionAuthorization
from src.history.common import (
    ConcurrentWriteError,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    MAX_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_FEATURED_WORKS,
    PUBLICATION_TYPES,
    PublicationStatus,
    _publication_key,
    _set_status,
    _utc_timestamp,
    logger,
)
from src.history.storage import (
    _enqueue_staging_media_cleanup,
    _require_production_authorization,
    _restore_history_snapshot_in_place,
    _upload_history,
    load_history_with_etag,
)
from src.history.queries import (
    _is_stale_pending,
    artwork_is_globally_protected,
)


def recover_stale_reservations(now: datetime | None = None) -> int:
    """Mark safely identifiable stale PENDING records as EXPIRED.

    The history is only written when a record changes, and the existing ETag
    conditional write protects recovery from concurrent reservations.
    """
    history, etag = load_history_with_etag()
    original_history = copy.deepcopy(history)
    recovery_time = now or datetime.now(timezone.utc)
    if recovery_time.tzinfo is None or recovery_time.utcoffset() is None:
        raise ValueError("Recovery time must be timezone-aware")
    recovery_time = recovery_time.astimezone(timezone.utc)

    groups: dict[str, list[Dict[str, Any]]] = {}
    for item in history.get("posted_artworks", []):
        if isinstance(item, dict):
            groups.setdefault(_publication_key(item), []).append(item)

    recovered = 0
    expired_at = _utc_timestamp(recovery_time)
    try:
        for records in groups.values():
            if records and all(
                _is_stale_pending(item, recovery_time) for item in records
            ):
                _set_status(records, PublicationStatus.EXPIRED, authoritative=True)
                publication_id = _publication_key(records[0])
                for item in records:
                    item["expired_at"] = expired_at
                    item["expiration_reason"] = (
                        "pending_ttl_expired_before_publish_boundary"
                    )
                _enqueue_staging_media_cleanup(
                    history,
                    publication_id,
                    records,
                    eligible_at=expired_at,
                    reason="pending_ttl_expired_before_publish_boundary",
                )
                recovered += len(records)
    except Exception:
        _restore_history_snapshot_in_place(history, original_history)
        raise

    if recovered:
        try:
            _upload_history(history, etag)
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        logger.info(f"Marked {recovered} stale reservation(s) as EXPIRED.")

    return recovered

def _reservation_record(
    artwork_data: Dict[str, Any],
    *,
    publication_id: str | None = None,
    publication_role: str | None = None,
    cover_artwork_id: str | None = None,
    featured_artwork_ids: Sequence[str] | None = None,
    featured_position: int | None = None,
    theme_id: str | None = None,
    theme_family: str | None = None,
    carousel_format: str | None = None,
    publication_metadata: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    artwork_id = normalize_artwork_id(artwork_data["id"])
    period_or_style = artwork_data.get("period_or_style") or artwork_data.get("period") or "UNKNOWN"
    artist_group = artwork_data.get("artist_group") or artwork_data.get("normalized_artist_key")
    orientation = artwork_data.get("orientation") or artwork_data.get("published_orientation") or "UNKNOWN"
    semantic_family = artwork_data.get("semantic_family") or "UNKNOWN"
    luminance_bucket = artwork_data.get("luminance_bucket") or artwork_data.get("visual_tone") or "UNKNOWN"
    dominant_color = artwork_data.get("dominant_color") or artwork_data.get("visual_color_family") or "UNKNOWN"
    record = {
        "id": artwork_id,
        "title": artwork_data.get("title"),
        "artist": artwork_data.get("artist"),
        "museum_name": artwork_data.get("museum"),
        "artist_name": artwork_data.get("artist"),
        "visual_category": artwork_data.get("visual_category", "other"),
        "medium": artwork_data.get("medium", "other"),
        "period": artwork_data.get("period", "unknown"),
        "period_or_style": period_or_style,
        "style_or_period": period_or_style,
        "region": artwork_data.get("region", "unknown"),
        "artist_group": artist_group or "UNKNOWN",
        "published_orientation": orientation,
        "orientation": orientation,
        "normalized_artist_key": artist_group,
        "semantic_family": semantic_family,
        "visual_tone": luminance_bucket,
        "luminance_bucket": luminance_bucket,
        "visual_color_family": dominant_color,
        "dominant_color": dominant_color,
        "engagement_features": {},
        "quality_score": artwork_data.get("quality_score"),
        "measurement_coverage": artwork_data.get("measurement_coverage"),
        "selection_score": artwork_data.get("selection_score"),
        "learned_score": artwork_data.get("learned_score"),
        "engagement_confidence": artwork_data.get("engagement_confidence"),
        "quality_component": artwork_data.get("quality_component"),
        "engagement_component": artwork_data.get("engagement_component"),
        "diversity_component": artwork_data.get("diversity_component"),
        "exploration_component": artwork_data.get("exploration_component"),
        "exploration_selected": artwork_data.get("exploration_selected"),
        "engagement_applied": artwork_data.get("engagement_applied", False),
        "source": artwork_data.get("source"),
        "artwork_url": artwork_data.get("artwork_url"),
        "credit_line": artwork_data.get("credit_line"),
        "license": artwork_data.get("license"),
        "is_public_domain": artwork_data.get("is_public_domain"),
        "rights_status": artwork_data.get("rights_status"),
        "rights_text": artwork_data.get("rights_text"),
        "copyright_notice": artwork_data.get("copyright_notice"),
        "image_width": artwork_data.get("image_width"),
        "image_height": artwork_data.get("image_height"),
        "published_width": artwork_data.get("published_width"),
        "published_height": artwork_data.get("published_height"),
        "published_image_format": artwork_data.get("published_image_format"),
        "published_image_file_size": artwork_data.get("published_image_file_size"),
        "source_width": artwork_data.get("source_width"),
        "source_height": artwork_data.get("source_height"),
        "source_image_format": artwork_data.get("source_image_format"),
        "source_image_file_size": artwork_data.get("source_image_file_size"),
        "exif_orientation": artwork_data.get("exif_orientation"),
        "image_processing": artwork_data.get("image_processing"),
        "compatibility_conversion": artwork_data.get("compatibility_conversion"),
        "source_bytes_preserved": artwork_data.get("source_bytes_preserved"),
        "jpeg_compatibility_quality": artwork_data.get(
            "jpeg_compatibility_quality"
        ),
        "compatibility_attempts": artwork_data.get("compatibility_attempts"),
        "content_type": artwork_data.get("content_type", "SINGLE_ARTWORK"),
        "publication_type": "SINGLE",
        "status": "PENDING",
        "media_id": None,
        "reservation_id": str(uuid.uuid4()),
        "reserved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if publication_id is not None:
        record.update(
            {
                "publication_id": publication_id,
            }
        )
    if publication_role is not None:
        record.update(
            {
                "publication_type": "CAROUSEL",
                "publication_role": publication_role,
                "cover_artwork_id": cover_artwork_id,
                "featured_artwork_ids": list(featured_artwork_ids or ()),
            }
        )
        if featured_position is not None:
            record["featured_position"] = featured_position
        if theme_id is not None:
            record.update(
                {
                    "theme_id": theme_id,
                    "theme_family": theme_family,
                    "carousel_format": carousel_format,
                }
            )
        if (
            publication_role == "COVER"
            or (cover_artwork_id is None and featured_position == 1)
        ) and publication_metadata is not None:
            record["publication_metadata"] = dict(publication_metadata)
    return record


def reserve_artworks(
    artwork_data_items: Iterable[Dict[str, Any]],
    publication_type: str,
    publication_id: str | None = None,
) -> str:
    """Atomically reserve every artwork for one future feed publication."""
    artworks = list(artwork_data_items)
    if publication_type not in PUBLICATION_TYPES:
        raise ValueError(f"Unsupported publication type: {publication_type}")
    if publication_type == "single" and len(artworks) != 1:
        raise ValueError("Single publications require exactly one artwork")
    if publication_type == "carousel" and len(artworks) < 2:
        raise ValueError("Carousel publications require at least two artworks")

    artwork_ids = [normalize_artwork_id(artwork["id"]) for artwork in artworks]
    if len(artwork_ids) != len(set(artwork_ids)):
        raise ValueError("Cannot reserve duplicate artwork IDs in one publication")
    stable_publication_id = (publication_id or str(uuid.uuid4())).strip()
    if not stable_publication_id:
        raise ValueError("Publication ID must not be empty")

    requested_ids = set(artwork_ids)
    for attempt in range(1, HISTORY_CONDITIONAL_WRITE_ATTEMPTS + 1):
        history, etag = load_history_with_etag()
        original_history = copy.deepcopy(history)
        now = datetime.now(timezone.utc)
        try:
            collision = {item for item in requested_ids
                         if artwork_is_globally_protected(history, item, now=now)}
            if collision:
                raise RuntimeError(
                    f"Artwork {sorted(collision)[0]} is already protected by history"
                )

            retained_records = []
            for item in history.get("posted_artworks", []):
                item_id = item.get("id") if isinstance(item, dict) else None
                canonical_id = (
                    normalize_artwork_id(item_id) if isinstance(item_id, str) else None
                )
                if canonical_id not in requested_ids:
                    retained_records.append(item)
                    continue
                if (
                    str(item.get("status", "")).upper()
                    == PublicationStatus.EXPIRED.value
                    or _is_stale_pending(item, now)
                ):
                    continue
                raise RuntimeError(
                    f"Artwork {canonical_id} is already protected by history"
                )

            records = []
            for artwork in artworks:
                record = _reservation_record(
                    artwork,
                    publication_id=stable_publication_id,
                )
                record["publication_type"] = publication_type
                record["content_type"] = artwork.get("content_type")
                records.append(record)
            history["posted_artworks"] = retained_records + records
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
                "feed_reservation_history_conflict publication_id=%s retry=%s/%s",
                stable_publication_id,
                attempt + 1,
                HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
            )
            continue
        except Exception:
            _restore_history_snapshot_in_place(history, original_history)
            raise
        logger.info(
            "Reserved %s artwork(s) for %s publication %s in R2 history (PENDING).",
            len(artworks),
            publication_type,
            stable_publication_id,
        )
        return stable_publication_id
    raise AssertionError("unreachable")


def reserve_artwork(
    artwork_data: Dict[str, Any], publication_id: str | None = None
) -> str:
    """Backward-compatible one-artwork reservation helper."""
    return reserve_artworks([artwork_data], "single", publication_id)


def reserve_carousel(
    cover_artwork: Dict[str, Any] | None, featured_artworks: Sequence[Dict[str, Any]], *,
    theme_id: str | None = None, theme_family: str | None = None,
    carousel_format: str | None = None, publication_metadata: Mapping[str, Any] | None = None,
    authorization: ProductionAuthorization | None = None,
) -> str:
    return _reserve_carousel_sources(cover_artwork, featured_artworks, theme_id=theme_id,
                                    theme_family=theme_family, carousel_format=carousel_format,
                                    publication_metadata=publication_metadata, authorization=authorization)


def _reserve_carousel_sources(
    cover_artwork: Dict[str, Any] | None,
    featured_artworks: Sequence[Dict[str, Any]],
    *,
    theme_id: str | None = None,
    theme_family: str | None = None,
    carousel_format: str | None = None,
    publication_metadata: Mapping[str, Any] | None = None,
    authorization: ProductionAuthorization | None = None,
) -> str:
    """Atomically reserve either (cover + 3–8 featured) or (composite-cover 3–8 featured) works."""
    if not MIN_RESERVED_FEATURED_WORKS <= len(featured_artworks) <= MAX_RESERVED_FEATURED_WORKS:
        raise ValueError(
            "Carousel history reservation requires between "
            f"{MIN_RESERVED_FEATURED_WORKS} and {MAX_RESERVED_FEATURED_WORKS} featured artworks"
        )

    cover_id = normalize_artwork_id(cover_artwork["id"]) if cover_artwork is not None else None
    featured_ids = [normalize_artwork_id(artwork["id"]) for artwork in featured_artworks]
    publication_ids = [cover_id, *featured_ids] if cover_id is not None else list(featured_ids)
    if len(set(publication_ids)) != len(publication_ids):
        raise ValueError(
            "Carousel cover and featured artwork IDs must all be distinct canonical IDs"
        )

    theme_metadata = (theme_id, theme_family, carousel_format)
    if any(value is not None for value in theme_metadata):
        if not all(isinstance(value, str) and value for value in theme_metadata):
            raise ValueError("Carousel theme_id, theme_family, and carousel_format must be supplied together")
        try:
            ThemeFamily(theme_family)
            CarouselFormat(carousel_format)
        except ValueError as error:
            raise ValueError(f"Invalid carousel theme metadata: {error}") from error

    validated_publication_metadata = None
    if publication_metadata is not None:
        try:
            validated_publication_metadata = CarouselExperimentMetadata.model_validate(
                publication_metadata
            )
        except ValidationError as error:
            raise ValueError("Invalid carousel experiment metadata") from error
        if validated_publication_metadata.featured_count != len(featured_artworks):
            raise ValueError(
                "Carousel experiment featured_count must match reserved artworks"
            )

    history, etag = load_history_with_etag()
    now = datetime.now(timezone.utc)
    _require_production_authorization(history, authorization, now)
    collisions = {item for item in publication_ids
                  if artwork_is_globally_protected(history, item, now=now)}
    if collisions:
        raise RuntimeError(
            "Carousel reservation collided with protected artwork(s): "
            + ", ".join(sorted(collisions))
        )

    # Remove only expired/stale records for these IDs. Legacy and active records
    # were rejected above and are never reinterpreted.
    publication_id_set = set(publication_ids)
    history["posted_artworks"] = [
        item
        for item in history.get("posted_artworks", [])
        if not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or normalize_artwork_id(item["id"]) not in publication_id_set
    ]
    publication_id = str(uuid.uuid4())
    if authorization is not None:
        history["consumed_authorizations"].append({
            "key": authorization.key,
            "run_id": authorization.run_id,
            "publication_id": publication_id,
            "consumed_at": _utc_timestamp(now),
        })
    dumped_metadata = (
        validated_publication_metadata.model_dump(exclude_none=True)
        if validated_publication_metadata
        else None
    )
    if cover_artwork is not None:
        cover_payload = dict(cover_artwork)
        cover_payload["content_type"] = "CAROUSEL_COVER"
        history["posted_artworks"].append(
            _reservation_record(
                cover_payload,
                publication_id=publication_id,
                publication_role="COVER",
                cover_artwork_id=cover_id,
                featured_artwork_ids=featured_ids,
                theme_id=theme_id,
                theme_family=theme_family,
                carousel_format=carousel_format,
                publication_metadata=dumped_metadata,
            )
        )
    for position, artwork in enumerate(featured_artworks, start=1):
        featured_payload = dict(artwork)
        featured_payload["content_type"] = "CAROUSEL_FEATURED"
        history["posted_artworks"].append(
            _reservation_record(
                featured_payload,
                publication_id=publication_id,
                publication_role="FEATURED",
                cover_artwork_id=cover_id,
                featured_artwork_ids=featured_ids,
                featured_position=position,
                theme_id=theme_id,
                theme_family=theme_family,
                carousel_format=carousel_format,
                publication_metadata=dumped_metadata if cover_artwork is None and position == 1 else None,
            )
        )

    if authorization is not None and authorization.is_scheduled_feed:
        from src.feed_schedule import reserve_in_history
        reserve_in_history(history, authorization, publication_id, now)
    _upload_history(history, etag)
    logger.info(
        "Reserved carousel publication=%s cover=%s featured=%s in one R2 write.",
        publication_id,
        cover_id or "composite",
        ",".join(featured_ids),
    )
    return publication_id


def reserve_single_publication(
    artwork_data: Dict[str, Any],
    *,
    authorization: ProductionAuthorization | None = None,
    publication_metadata: Mapping[str, Any] | None = None,
) -> str:
    """Atomically reserve one artwork for a single-feed publication."""
    metadata = None
    if publication_metadata is not None:
        metadata = FeedEditorialMetadata.model_validate(publication_metadata).model_dump(exclude_none=True)
    artwork_id = normalize_artwork_id(artwork_data["id"])
    history, etag = load_history_with_etag()
    now = datetime.now(timezone.utc)
    _require_production_authorization(history, authorization, now)
    if artwork_is_globally_protected(history, artwork_id, now=now):
        raise RuntimeError(
            f"Single publication reservation collided with protected artwork: {artwork_id}"
        )

    history["posted_artworks"] = [
        item
        for item in history.get("posted_artworks", [])
        if not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or normalize_artwork_id(item["id"]) != artwork_id
    ]
    publication_id = str(uuid.uuid4())
    payload = dict(artwork_data)
    payload["content_type"] = "SINGLE_ARTWORK"
    record = _reservation_record(payload, publication_id=publication_id)
    record["publication_type"] = "single"
    if metadata:
        record["publication_metadata"] = metadata
    history["posted_artworks"].append(record)
    if authorization is not None:
        history["consumed_authorizations"].append({
            "key": authorization.key,
            "run_id": authorization.run_id,
            "publication_id": publication_id,
            "consumed_at": _utc_timestamp(now),
        })
    if authorization is not None and authorization.is_scheduled_feed:
        from src.feed_schedule import reserve_in_history
        reserve_in_history(history, authorization, publication_id, now)
    _upload_history(history, etag)
    logger.info(
        "Reserved single publication=%s artwork=%s in one R2 write.",
        publication_id,
        artwork_id,
    )
    return publication_id
