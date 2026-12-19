"""Conservative fresh-source confirmation using existing bounded museum adapters."""

import logging
import random
from collections.abc import Sequence

from src.feed_content import PreparedFeedContent
from src.models import CONFIRMED_RIGHTS_STATUSES
from src.museums.base import MuseumAdapter
from src.rights_policy import is_non_commercial_artwork

logger = logging.getLogger(__name__)

# Licences a Studio-approved package may rely on when the live source cannot answer.
STORED_OPEN_LICENSES = frozenset({"CC0-1.0", "PDM-1.0"})


def _approved(content: PreparedFeedContent) -> bool:
    raw = (content.publication_metadata or {}).get("approval_status")
    return isinstance(raw, str) and raw.strip().casefold() == "approved"


def _stored_rights_confirmed(artwork: dict) -> bool:
    """Rights recorded at approval time: public domain, confirmed status, CC0 or PDM licence."""
    return (artwork.get("is_public_domain") is True
            and artwork.get("rights_status") in CONFIRMED_RIGHTS_STATUSES
            and artwork.get("license") in STORED_OPEN_LICENSES)


def revalidate_source_rights(content: PreparedFeedContent, *,
                             adapters: Sequence[MuseumAdapter] | None = None) -> bool:
    if adapters is None:
        from src.art_fetcher import get_museum_adapters
        adapters = tuple(get_museum_adapters())
    sources = {adapter.source_id: adapter for adapter in adapters}
    # A human-approved package keeps its verified stored rights when the live source
    # is missing or cannot answer; a live answer that denies public domain still rejects.
    stored_fallback = _approved(content)
    cover = content.cover_artwork  # shown like any other work, so its rights are checked again too
    for artwork in (*content.artworks, *([cover] if cover else [])):
        identifier = artwork["id"]
        source = identifier.split("_", 1)[0]
        if is_non_commercial_artwork(artwork):
            # Owner rule 2026-12-11: never publish a non-commercial institution's work,
            # even when an aggregator reports an open licence and a human approved it.
            logger.warning("prepared_rights_unconfirmed source=%s reason=non_commercial_source", source)
            return False
        adapter = sources.get(source)
        title = artwork.get("title")
        fallback_ok = stored_fallback and _stored_rights_confirmed(artwork)
        if adapter is None or not isinstance(title, str) or not title.strip():
            if fallback_ok:
                logger.info("prepared_rights_stored source=%s reason=no_live_adapter", source)
                continue
            logger.warning("prepared_rights_unconfirmed source=%s reason=no_live_adapter", source)
            return False
        try:
            candidates = adapter.fetch_candidates(limit=20, query=title[:200], rng=random.Random(identifier),
                                                  verification_id=identifier.split("_", 1)[1])
        except Exception as error:
            if fallback_ok:
                logger.info("prepared_rights_stored source=%s reason=source_error error=%s", source, type(error).__name__)
                continue
            logger.warning("prepared_rights_unconfirmed source=%s error=%s", source, type(error).__name__)
            return False
        matches = [candidate for candidate in candidates if candidate.canonical_id == identifier]
        if len(matches) == 1 and (not matches[0].is_public_domain
                                  or matches[0].rights_status not in CONFIRMED_RIGHTS_STATUSES):
            logger.warning("prepared_rights_unconfirmed source=%s reason=live_rights_denied", source)
            return False
        if len(matches) != 1:
            if fallback_ok:
                logger.info("prepared_rights_stored source=%s reason=no_exact_live_match", source)
                continue
            logger.warning("prepared_rights_unconfirmed source=%s reason=exact_identity_or_rights", source)
            return False
    return True
