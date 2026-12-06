"""Shared constants, errors, status types, and small helpers for publication history."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from botocore.config import Config
from typing import Any, Dict, Iterable, Sequence, TypeVar
from src.carousel_policy import (
    MAX_FEATURED_WORKS,
    MIN_FEATURED_WORKS,
)
from src.models import (
    normalize_artwork_id,
)


logging.basicConfig(level=logging.INFO)
# Keep the historical logger name so log routing and filters stay unchanged.
logger = logging.getLogger("src.history_tracker")

HISTORY_OBJECT_KEY = "posted_history.json"
# Must exceed the workflow's 45-minute hard timeout and normal publish duration.
PENDING_RESERVATION_TTL = timedelta(hours=2)
HISTORY_CONDITIONAL_WRITE_ATTEMPTS = 3
STAGING_MEDIA_CLEANUP_QUEUE_KEY = "staging_media_cleanup_queue"
GRID_COLOR_TONES = [
    "red", "blue", "green", "yellow", "purple", "brown",
    "monochrome", "warm", "cool",
]
PUBLICATION_TYPES = {"single", "carousel"}
R2_CLIENT_CONFIG = Config(
    connect_timeout=10,
    read_timeout=30,
    retries={"total_max_attempts": 1, "mode": "standard"},
)

class ConcurrentWriteError(Exception):
    """Raised when an R2 history write loses its compare-and-swap condition."""
    pass

class CorruptedHistoryError(Exception):
    """Raised when R2 history JSON is malformed."""
    pass


class PublicationStatus(str, Enum):
    PENDING = "PENDING"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    AMBIGUOUS = "AMBIGUOUS"
    EXPIRED = "EXPIRED"


REEL_HISTORY_KEYS = (
    "reel_reservations",
    "reel_publications",
    "reel_publication_count",
    "reel_staging_cleanup_queue",
)


@dataclass(frozen=True)
class PublicationUnit:
    publication_id: str
    publication_type: str
    artwork_ids: tuple[str, ...]
    status: PublicationStatus | None
    record_statuses: tuple[str, ...]
    container_id: str | None
    child_container_ids: tuple[str, ...]
    publish_started_at: datetime | None
    publish_response_media_id: str | None
    reserved_at: datetime | None


_MutationResult = TypeVar("_MutationResult")


def _parse_reserved_at(value: Any) -> datetime | None:
    """Parse an aware UTC reservation timestamp; return None for unsafe values."""
    if not isinstance(value, str) or not value:
        return None

    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    return timestamp.astimezone(timezone.utc)


def _utc_timestamp(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Lifecycle timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _publication_key(item: Dict[str, Any]) -> str:
    publication_id = item.get("publication_id")
    if isinstance(publication_id, str) and publication_id:
        return publication_id
    reservation_id = item.get("reservation_id")
    if isinstance(reservation_id, str) and reservation_id:
        return f"legacy-single:{reservation_id}"
    artwork_id = item.get("id")
    return f"legacy-artwork:{normalize_artwork_id(artwork_id) if isinstance(artwork_id, str) else 'unknown'}"


def _uniform_status(records: Sequence[Dict[str, Any]]) -> PublicationStatus:
    statuses = {str(record.get("status", "")).upper() for record in records}
    if len(statuses) != 1:
        raise RuntimeError(
            "Publication unit has inconsistent lifecycle states: "
            + ", ".join(sorted(statuses))
        )
    try:
        return PublicationStatus(next(iter(statuses)))
    except ValueError as error:
        raise RuntimeError("Publication unit has an unknown lifecycle state") from error


def _set_status(
    records: Sequence[Dict[str, Any]],
    target: PublicationStatus,
    *,
    authoritative: bool = False,
) -> PublicationStatus:
    current = _uniform_status(records)
    if current is target:
        return current
    legal = {
        PublicationStatus.PENDING: {
            PublicationStatus.PUBLISHING,
            PublicationStatus.AMBIGUOUS,
            PublicationStatus.EXPIRED,
        },
        PublicationStatus.PUBLISHING: {
            PublicationStatus.PUBLISHED,
            PublicationStatus.AMBIGUOUS,
            PublicationStatus.EXPIRED,
        },
        PublicationStatus.AMBIGUOUS: {
            PublicationStatus.PUBLISHED,
            PublicationStatus.EXPIRED,
        },
        PublicationStatus.PUBLISHED: set(),
        PublicationStatus.EXPIRED: set(),
    }
    if target not in legal[current]:
        raise RuntimeError(f"Illegal publication transition {current.value} -> {target.value}")
    if current is PublicationStatus.AMBIGUOUS and target is PublicationStatus.EXPIRED and not authoritative:
        raise RuntimeError("AMBIGUOUS may expire only with authoritative non-publication evidence")
    for record in records:
        record["status"] = target.value
    return current


class ProtectedArtworkIds(set[str]):
    def __init__(self, values: Iterable[str], blocked_sources: Iterable[str]):
        super().__init__(values)
        self.blocked_sources = frozenset(blocked_sources)

    def __contains__(self, value: object) -> bool:
        if not isinstance(value, str):
            return False
        canonical_id = normalize_artwork_id(value)
        return (
            canonical_id.split("_", 1)[0] in self.blocked_sources
            or super().__contains__(canonical_id)
        )


MIN_RESERVED_FEATURED_WORKS = min(3, MIN_FEATURED_WORKS)
MAX_RESERVED_FEATURED_WORKS = MAX_FEATURED_WORKS
MIN_RESERVED_TOTAL_SLIDES = MIN_RESERVED_FEATURED_WORKS + 1
