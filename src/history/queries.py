"""Read-only queries over publication history (protected ids, recent publications, themes)."""

from datetime import datetime, timezone
from pydantic import ValidationError
from typing import Any, Dict, Mapping, Sequence, Set
from src.carousel_themes import CarouselFormat, ThemeFamily, ThemeHistorySlot
from src.models import (
    PublicationRecord,
    ReelPublicationStatus,
    ReelReservationRecord,
    normalize_artwork_id,
)
from src import publication_state
from src.history.common import (
    CorruptedHistoryError,
    PENDING_RESERVATION_TTL,
    ProtectedArtworkIds,
    PublicationStatus,
    _parse_reserved_at,
    logger,
)
from src.history.validation import (
    _grid_publication_count,
    _validated_publications,
    _validated_reel_history,
)
from src.history.storage import (
    load_history_with_etag,
)


def _is_stale_pending(item: Dict[str, Any], now: datetime) -> bool:
    """Return True only when a PENDING record is safely provably stale."""
    if str(item.get("status", "")).upper() != "PENDING":
        return False

    reserved_at = _parse_reserved_at(item.get("reserved_at"))
    if reserved_at is None:
        return False

    return now.astimezone(timezone.utc) - reserved_at >= PENDING_RESERVATION_TTL

def _is_stale_reel_pending(
    reservation: ReelReservationRecord, now: datetime
) -> bool:
    return (
        reservation.status is ReelPublicationStatus.PENDING
        and now.astimezone(timezone.utc) - _parse_reserved_at(reservation.reserved_at)
        >= PENDING_RESERVATION_TTL
    )


def globally_protected_artwork_ids(
    history: Mapping[str, Any], *, now: datetime
) -> set[str]:
    """Return the shared feed/Reel duplicate lock set for one history snapshot."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Global protection time must be timezone-aware")
    current_time = now.astimezone(timezone.utc)
    reel_history = _validated_reel_history(history)
    protected: set[str] = publication_state.blocked_ids(history)

    posted_list = history.get("posted_artworks", [])
    if isinstance(posted_list, list):
        for item in posted_list:
            if not isinstance(item, Mapping):
                continue
            artwork_id = item.get("id")
            if not isinstance(artwork_id, str):
                continue
            status = str(item.get("status", "")).upper()
            if status == PublicationStatus.EXPIRED.value:
                continue
            if ("_safety_state" not in history and status == PublicationStatus.PENDING.value
                    and _is_stale_pending(item, current_time)):
                continue
            protected.add(normalize_artwork_id(artwork_id))

    # Preserve legacy feed reads: a malformed forward index never suppresses a
    # valid legacy artwork lock, while each individually valid feed publication
    # still contributes its proven artwork IDs.
    publications = history.get("publications", [])
    if isinstance(publications, list):
        for publication in publications:
            if not isinstance(publication, Mapping):
                continue
            try:
                validated = PublicationRecord.model_validate(publication)
            except ValidationError:
                continue
            protected.update(normalize_artwork_id(value) for value in validated.artwork_ids)

    for reservation in reel_history.reservations:
        if reservation.status is ReelPublicationStatus.EXPIRED:
            continue
        if "_safety_state" not in history and _is_stale_reel_pending(reservation, current_time):
            continue
        protected.add(normalize_artwork_id(reservation.artwork_id))
    protected.update(
        normalize_artwork_id(publication.artwork_id)
        for publication in reel_history.publications
    )
    return protected


def artwork_is_globally_protected(
    history: Mapping[str, Any], artwork_id: str, *, now: datetime
) -> bool:
    canonical_id = normalize_artwork_id(artwork_id)
    source = canonical_id.split("_", 1)[0]
    return (
        source in publication_state.blocked_sources(history)
        or canonical_id in globally_protected_artwork_ids(history, now=now)
    )


def get_posted_ids() -> Set[str]:
    """Return the shared feed/Reel set protected from automatic reuse."""
    history, _ = load_history_with_etag()
    return ProtectedArtworkIds(
        globally_protected_artwork_ids(history, now=datetime.now(timezone.utc)),
        publication_state.blocked_sources(history),
    )

def _confirmed_artworks(history: Dict[str, Any]) -> list[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    return [
        item
        for item in history.get("posted_artworks", [])
        if isinstance(item, dict)
        and not _is_stale_pending(item, now)
        and str(item.get("status", "")).upper() in {"", "PUBLISHED"}
    ]


def _ordered_confirmed_artworks(
    history: Dict[str, Any], publications: list[Dict[str, Any]]
) -> list[Dict[str, Any]]:
    """Order forward records by publication while preserving legacy rows."""
    confirmed = _confirmed_artworks(history)
    known_publication_ids = {publication["id"] for publication in publications}
    legacy_artworks: list[Dict[str, Any]] = []
    artworks_by_publication: Dict[str, Dict[str, Dict[str, Any]]] = {}

    for artwork in confirmed:
        publication_id = artwork.get("publication_id")
        if not isinstance(publication_id, str):
            legacy_artworks.append(artwork)
            continue
        if publication_id not in known_publication_ids:
            # Donor role-bearing history may predate the additive publication index.
            # Reconciliation can also prove publication from a container status
            # without yielding the published media ID required by PublicationRecord.
            unindexed_reconciliation = (
                artwork.get("reconciliation_result") == "CONFIRMED_PUBLISHED"
                and not artwork.get("media_id")
            )
            if not publications or unindexed_reconciliation:
                legacy_artworks.append(artwork)
                continue
            raise CorruptedHistoryError(
                f"Published artwork {artwork.get('id')} references an unknown publication"
            )
        artwork_id = artwork.get("id")
        if not isinstance(artwork_id, str):
            raise CorruptedHistoryError(
                f"Published artwork in {publication_id} has no string ID"
            )
        canonical_id = normalize_artwork_id(artwork_id)
        publication_artworks = artworks_by_publication.setdefault(publication_id, {})
        if canonical_id in publication_artworks:
            raise CorruptedHistoryError(
                f"Publication {publication_id} has duplicate artwork {canonical_id}"
            )
        publication_artworks[canonical_id] = artwork

    ordered = list(legacy_artworks)
    for publication in publications:
        publication_id = publication["id"]
        publication_artworks = artworks_by_publication.pop(publication_id, {})
        expected_ids = [
            normalize_artwork_id(artwork_id)
            for artwork_id in publication["artwork_ids"]
        ]
        if set(publication_artworks) != set(expected_ids):
            raise CorruptedHistoryError(
                f"Publication {publication_id} artwork links do not match posted_artworks"
            )
        for artwork_id in expected_ids:
            artwork = publication_artworks[artwork_id]
            if artwork.get("media_id") != publication["media_id"]:
                raise CorruptedHistoryError(
                    f"Publication {publication_id} media ID does not match artwork {artwork_id}"
                )
            ordered.append(artwork)
    if artworks_by_publication:
        raise CorruptedHistoryError("Published artworks reference unvalidated publications")
    return ordered


def get_recent_history() -> list:
    """Return proven published history for diversity decisions."""
    history, _ = load_history_with_etag()
    publications = _validated_publications(history)
    return _ordered_confirmed_artworks(history, publications)


def get_recent_publications(limit: int | None = None) -> list[Dict[str, Any]]:
    """Return proven forward-only publications; legacy history yields none."""
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
    ):
        raise ValueError("Publication limit must be a non-negative integer or None")
    history, _ = load_history_with_etag()
    publications = _validated_publications(history)
    if limit is None:
        return list(publications)
    if limit == 0:
        return []
    return list(publications[-limit:])


def get_recent_artworks_by_publication(
    publication_limit: int,
) -> list[Dict[str, Any]]:
    """Flatten artworks from the last N logical publication slots."""
    if (
        isinstance(publication_limit, bool)
        or not isinstance(publication_limit, int)
        or publication_limit < 0
    ):
        raise ValueError("Publication limit must be a non-negative integer")
    if publication_limit == 0:
        return []
    history, _ = load_history_with_etag()
    publications = _validated_publications(history)
    groups: list[list[Dict[str, Any]]] = []
    groups_by_publication_id: Dict[str, list[Dict[str, Any]]] = {}
    for artwork in _ordered_confirmed_artworks(history, publications):
        publication_id = artwork.get("publication_id")
        if isinstance(publication_id, str):
            group = groups_by_publication_id.get(publication_id)
            if group is None:
                group = []
                groups_by_publication_id[publication_id] = group
                groups.append(group)
            group.append(artwork)
        else:
            groups.append([artwork])
    return [artwork for group in groups[-publication_limit:] for artwork in group]


def get_recent_carousel_theme_history(limit: int = 24) -> list[ThemeHistorySlot]:
    """Return carousel-theme history as publication slots, never artwork rows.

    Current carousel records share a publication ID and collapse exactly. Older
    records use a shared media ID or reservation timestamp when available. A
    bare legacy ``theme`` entry remains readable without inventing a family or
    format; explicit single-artwork records are always ignored.
    """
    if limit < 1:
        raise ValueError("Theme history limit must be positive")

    history, _ = load_history_with_etag()
    slots: list[ThemeHistorySlot] = []
    seen_slot_keys: set[tuple[str, ...]] = set()
    previous_unkeyed_artwork_theme: str | None = None

    for index, item in enumerate(history.get("posted_artworks", [])):
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).upper()
        if status not in {"", "PUBLISHED", "AMBIGUOUS"}:
            continue

        publication_type = str(item.get("publication_type", "")).upper()
        content_type = str(item.get("content_type", "")).upper()
        if publication_type and publication_type != "CAROUSEL":
            continue
        if content_type == "SINGLE_ARTWORK":
            continue

        raw_theme_id = item.get("theme_id", item.get("theme"))
        if not isinstance(raw_theme_id, str) or not (theme_id := raw_theme_id.strip()):
            continue

        raw_family = item.get("theme_family")
        try:
            theme_family = ThemeFamily(raw_family) if raw_family else None
        except (TypeError, ValueError):
            theme_family = None
        raw_format = item.get("carousel_format")
        try:
            carousel_format = CarouselFormat(raw_format) if raw_format else None
        except (TypeError, ValueError):
            carousel_format = None

        publication_id = item.get("publication_id")
        media_id = item.get("media_id")
        reserved_at = item.get("reserved_at")
        if isinstance(publication_id, str) and publication_id:
            slot_key = ("publication", publication_id)
        elif isinstance(media_id, str) and media_id:
            slot_key = ("media", media_id, theme_id)
        elif isinstance(reserved_at, str) and reserved_at:
            slot_key = ("reserved", reserved_at, theme_id)
        elif "id" not in item:
            # A publication-level legacy row represents one slot by itself.
            slot_key = ("legacy_publication", str(index))
        elif previous_unkeyed_artwork_theme == theme_id:
            # Consecutive legacy artwork rows for one carousel collapse safely.
            continue
        else:
            slot_key = ("legacy_artwork_run", str(index), theme_id)

        previous_unkeyed_artwork_theme = theme_id if "id" in item else None
        if slot_key in seen_slot_keys:
            continue
        seen_slot_keys.add(slot_key)
        slots.append(
            ThemeHistorySlot(
                theme_id=theme_id,
                theme_family=theme_family,
                carousel_format=carousel_format,
                publication_id=publication_id if isinstance(publication_id, str) else None,
            )
        )

    return slots[-limit:]


def has_conflicting_publication_state(
    artwork_ids: Sequence[str],
    *,
    expected_publication_id: str,
    now: datetime | None = None,
) -> bool:
    """Return True if any artwork is published, publishing, ambiguous, or locked by another publication."""
    target_ids = {normalize_artwork_id(artwork_id) for artwork_id in artwork_ids}
    if not target_ids:
        return False
    history, _ = load_history_with_etag()
    reference_time = now or datetime.now(timezone.utc)

    for publication in history.get("publications", []):
        if not isinstance(publication, dict):
            continue
        pub_artworks = publication.get("artwork_ids") or ()
        if any(
            isinstance(aid, str) and normalize_artwork_id(aid) in target_ids
            for aid in pub_artworks
        ):
            return True

    for item in history.get("posted_artworks", []):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        if normalize_artwork_id(item["id"]) not in target_ids:
            continue
        raw_status = item.get("status")
        if raw_status is None:
            return True
        status = str(raw_status).strip().upper()
        if status == PublicationStatus.EXPIRED.value:
            continue
        if status == PublicationStatus.PENDING.value:
            if item.get("publication_id") == expected_publication_id:
                continue
            if "_safety_state" in history or not _is_stale_pending(item, reference_time):
                return True
            continue
        # Fail closed on PUBLISHED, PUBLISHING, AMBIGUOUS, empty, or any unrecognized status.
        return True
    return False

def publication_outcome(artwork_ids: Sequence[str]) -> str:
    """``published``, ``not_published`` or ``unknown`` for one package, from the durable history.

    ``published`` needs a confirmed record with exactly these works. ``not_published`` needs the
    durable safety state and no trace of any of them beyond EXPIRED reservations: the publish
    boundary is written before ``media_publish`` is called, so an attempt always leaves a trace.
    Anything else is ``unknown``.
    """
    target_ids = {normalize_artwork_id(artwork_id) for artwork_id in artwork_ids}
    history, _ = load_history_with_etag()
    if not target_ids or "_safety_state" not in history:
        return "unknown"
    touched = False
    for publication in _validated_publications(history):
        published_ids = {normalize_artwork_id(artwork_id) for artwork_id in publication["artwork_ids"]}
        if published_ids == target_ids:
            return "published"
        touched = touched or bool(published_ids & target_ids)
    for item in history.get("posted_artworks", []):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return "unknown"
        if (normalize_artwork_id(item["id"]) in target_ids
                and str(item.get("status") or "").strip().upper() != PublicationStatus.EXPIRED.value):
            touched = True
    return "unknown" if touched else "not_published"


def get_grid_color_tone(read_only: bool = False) -> str:
    """Return the persisted tone; successful finalization advances rows."""
    history, _ = load_history_with_etag()
    publications = _validated_publications(history)
    tracked_count = _grid_publication_count(history, publications)
    current_tone = history.get("active_color_tone", "warm")
    if not isinstance(current_tone, str) or not current_tone.strip():
        current_tone = "warm"
    logger.info(
        "%s grid tone lookup. Using %s after %s tracked publication(s).",
        "Read-only" if read_only else "Production",
        current_tone,
        tracked_count,
    )
    return current_tone
