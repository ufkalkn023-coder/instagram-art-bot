"""Central, reversible feed eligibility policy for artwork rights metadata."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from enum import Enum
from typing import Protocol

from src.models import CONFIRMED_RIGHTS_STATUSES


RIGHTS_POLICY_ENV = "ARTFOLIO_RIGHTS_POLICY"

# Holding institutions whose images are licensed for non-commercial use only. The owner
# rule (2026-12-11) is absolute: never published, whatever licence an aggregator such as
# Wikidata or Wikimedia Commons reports for the reproduction.
# Institutions whose images are licensed for non-commercial use only (owner rule
# 2026-12-11). Matched on normalised whole words so "V&A", "V and A", "Victoria & Albert"
# and "Victoria and Albert Museum" all hit; codes cover id prefixes and museum codes.
NON_COMMERCIAL_SOURCES = ("victoria and albert", "v and a", "mauritshuis")
NON_COMMERCIAL_CODES = frozenset({"vam", "mauritshuis"})
_INSTITUTION_FIELDS = ("museum", "museum_name", "source", "institution", "holding_institution",
                       "collection", "credit_line", "credit", "museum_record_url")


def _normalise_institution(value: object) -> str:
    text = str(value or "").casefold().replace("&", " and ")
    text = re.sub(r"[^0-9a-z\u00c0-\u024f]+", " ", text)
    return f" {' '.join(text.split())} "


def is_non_commercial_source(museum: object) -> bool:
    name = _normalise_institution(museum)
    return any(f" {source} " in name for source in NON_COMMERCIAL_SOURCES) or name.strip() in NON_COMMERCIAL_CODES


def is_non_commercial_artwork(artwork: object) -> bool:
    """Any institution field, the museum code or the id prefix names a non-commercial source."""
    if not hasattr(artwork, "get"):
        return is_non_commercial_source(artwork)
    for key in ("museum_code", "source_id"):
        if str(artwork.get(key) or "").strip().casefold() in NON_COMMERCIAL_CODES:
            return True
    for key in ("id", "canonical_id", "artwork_id"):
        prefix = str(artwork.get(key) or "").split("_", 1)[0].strip().casefold()
        if prefix in NON_COMMERCIAL_CODES:
            return True
    return any(is_non_commercial_source(artwork.get(key)) for key in _INSTITUTION_FIELDS)


class RightsPolicyMode(str, Enum):
    PERMISSIVE = "permissive"
    STRICT_PUBLIC_DOMAIN = "strict_public_domain"


class RightsMetadata(Protocol):
    is_public_domain: bool
    rights_status: str | None


def resolve_rights_policy(
    environment: Mapping[str, str] | None = None,
) -> RightsPolicyMode:
    """Return the configured policy; non-production callers default to permissive."""
    values = os.environ if environment is None else environment
    configured = values.get(RIGHTS_POLICY_ENV, RightsPolicyMode.PERMISSIVE.value)
    try:
        return RightsPolicyMode(configured.strip().casefold())
    except (AttributeError, ValueError) as error:
        supported = ", ".join(mode.value for mode in RightsPolicyMode)
        raise ValueError(
            f"{RIGHTS_POLICY_ENV} must be one of: {supported}"
        ) from error


def is_rights_eligible(
    artwork: RightsMetadata,
    mode: RightsPolicyMode | None = None,
) -> bool:
    """Apply only the configured policy; metadata is never mutated or discarded."""
    active_mode = mode or resolve_rights_policy()
    if active_mode is RightsPolicyMode.PERMISSIVE:
        return True
    return bool(
        artwork.is_public_domain
        and artwork.rights_status in CONFIRMED_RIGHTS_STATUSES
    )
