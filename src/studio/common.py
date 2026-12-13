"""Shared constants, types, errors, and validators for the Carousel Studio."""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any



logger = logging.getLogger("src.carousel_studio_server")

DEFAULT_STUDIO_PORT = 38145
DEFAULT_STUDIO_DIR = Path(__file__).resolve().parents[2] / "data" / "studio"
BUFFER_TARGET_DAYS = 7
MAX_REQUEST_BYTES = 256_000
MAX_GENERATE_COUNT = 7
PREVIOUS_COVER_FILENAME = "previous_cover.jpg"
CONFIG_MARKER = '<script id="studio-config" type="application/json">null</script>'

_PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SLIDE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(?:jpg|jpeg|png)$", re.I)

DraftGenerator = Callable[..., dict[str, Any]]
PublishedIdsProvider = Callable[[], set[str]]
OnApproveCallback = Callable[[dict[str, Any], Path], None]
# Withdraws an approved package from the feed queue(s); returns a record, raises StudioError on failure.
OnWithdrawCallback = Callable[[dict[str, Any]], dict[str, Any]]
ReplacementProvider = Callable[..., dict[str, Any] | None]
LocalArtworksProvider = Callable[[], list[dict[str, Any]]]


class StudioError(Exception):
    """Structured HTTP-mapped error raised by CarouselStudioService."""

    def __init__(self, status: int, message: str, *, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.payload = payload or {"error": message}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_package_id(package_id: str) -> str:
    if not isinstance(package_id, str) or not _PACKAGE_ID_RE.fullmatch(package_id):
        raise StudioError(400, "Invalid package identifier.")
    return package_id


def _validate_slide_filename(filename: str) -> str:
    if not isinstance(filename, str) or not _SLIDE_NAME_RE.fullmatch(filename):
        raise StudioError(400, "Invalid slide filename.")
    return filename



def _call_with_supported_kwargs(fn: Callable[..., Any], **kwargs: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(**kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(**filtered)
