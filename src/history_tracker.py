"""Backward-compatible facade for durable publication history.

The implementation lives in the :mod:`src.history` package. This module keeps the
historical import path working for ``main.py``, ``src.publication_reconciliation``,
scripts, and tests, and exposes every module-level name the original single-file
module had (including imported collaborators such as ``datetime`` or ``random``).

Assigning an attribute on this module (for example ``monkeypatch.setattr`` in tests)
is forwarded to each ``src.history`` submodule that defines or imports that name, so
patching ``history_tracker.load_history_with_etag`` or ``history_tracker.datetime``
still affects every internal caller, exactly as with the original single module.
"""

# This module only re-exports names, so unused-import findings do not apply.
# ruff: noqa: F401

import sys as _sys
import types as _types
from typing import Any as _Any

# Original module-level imports, kept so ``history_tracker.<name>`` lookups still work.
import copy
import json
import os
import random
import uuid
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from uuid import UUID
import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError
from typing import Any, Callable, Dict, Iterable, Mapping, Sequence, Set, Tuple, TypeVar
from src.carousel_themes import CarouselFormat, ThemeFamily, ThemeHistorySlot
from src.carousel_policy import (
    MAX_FEATURED_WORKS,
    MAX_TOTAL_SLIDES,
    MIN_FEATURED_WORKS,
)
from src.models import (
    CarouselExperimentMetadata,
    FeedEditorialMetadata,
    PublicationRecord,
    ReelCleanupQueueEntry,
    ReelPublicationRecord,
    ReelPublicationStatus,
    ReelReleaseIdentity,
    ReelReservationRecord,
    ValidatedReelHistory,
    normalize_artwork_id,
)
from src import r2_media, publication_state
from src.production_authorization import ProductionAuthorization, ProductionAuthorizationError

from src.history import common as _common
from src.history import validation as _validation
from src.history import storage as _storage
from src.history import queries as _queries
from src.history import reservations as _reservations
from src.history import reels as _reels
from src.history import lifecycle as _lifecycle
from src.history import reconciliation as _reconciliation
from src.history.common import (
    ConcurrentWriteError,
    CorruptedHistoryError,
    GRID_COLOR_TONES,
    HISTORY_CONDITIONAL_WRITE_ATTEMPTS,
    HISTORY_OBJECT_KEY,
    MAX_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_FEATURED_WORKS,
    MIN_RESERVED_TOTAL_SLIDES,
    PENDING_RESERVATION_TTL,
    PUBLICATION_TYPES,
    ProtectedArtworkIds,
    PublicationStatus,
    PublicationUnit,
    R2_CLIENT_CONFIG,
    REEL_HISTORY_KEYS,
    STAGING_MEDIA_CLEANUP_QUEUE_KEY,
)
from src.history.validation import (
    validate_carousel_history_for_production,
)
from src.history.storage import (
    load_history_with_etag,
    load_legacy_history_for_migration,
)
from src.history.queries import (
    artwork_is_globally_protected,
    get_grid_color_tone,
    get_posted_ids,
    get_recent_artworks_by_publication,
    get_recent_carousel_theme_history,
    get_recent_history,
    get_recent_publications,
    globally_protected_artwork_ids,
    has_conflicting_publication_state,
    publication_outcome,
)
from src.history.reservations import (
    recover_stale_reservations,
    reserve_artwork,
    reserve_artworks,
    reserve_carousel,
    reserve_single_publication,
)
from src.history.reels import (
    acknowledge_reel_staging_cleanup,
    expire_reel_before_media_publish,
    finalize_reel_publication,
    get_reel_reservation,
    list_reel_staging_cleanup_publication_ids,
    list_unresolved_reel_reservations,
    mark_reel_ambiguous,
    record_reel_permalink,
    record_reel_publish_response,
    record_reel_reconciliation_evidence,
    record_reel_staging,
    reserve_reel,
    start_reel_publication_attempt,
)
from src.history.lifecycle import (
    confirm_artwork,
    confirm_artworks_and_record_publication,
    confirm_carousel_publication,
    confirm_publication,
    mark_artwork_ambiguous,
    mark_artworks_ambiguous,
    mark_artworks_pending,
    mark_artworks_publishing,
    mark_publication_not_published,
    record_publish_response,
    start_publication_attempt,
)
from src.history.reconciliation import (
    acknowledge_staging_media_cleanup,
    list_staging_media_cleanup_publication_ids,
    list_unresolved_publication_units,
    record_reconciliation_result,
)

_IMPLEMENTATION_MODULES: tuple[_types.ModuleType, ...] = (
    _common,
    _validation,
    _storage,
    _queries,
    _reservations,
    _reels,
    _lifecycle,
    _reconciliation,
)

# Re-export private helpers too (e.g. ``_upload_history``, ``_validated_etag``) so
# existing ``history_tracker.<attr>`` lookups and patches keep working.
for _module in _IMPLEMENTATION_MODULES:
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals().setdefault(_name, _value)
del _module, _name, _value


class _CompatModule(_types.ModuleType):
    def __setattr__(self, name: str, value: _Any) -> None:
        super().__setattr__(name, value)
        for module in _IMPLEMENTATION_MODULES:
            if name in vars(module):
                setattr(module, name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        for module in _IMPLEMENTATION_MODULES:
            if name in vars(module):
                delattr(module, name)


_sys.modules[__name__].__class__ = _CompatModule
