"""Backward-compatible facade for the Carousel Studio.

The implementation lives in the :mod:`src.studio` package. This module keeps the
historical import path working (``scripts/studio.py``, other scripts, and tests) and
re-exports every module-level name the original single-file module exposed.

Assigning an attribute on this module (for example ``monkeypatch.setattr`` in tests)
is forwarded to each ``src.studio`` submodule that defines or imports that name, which
preserves the single-namespace patching semantics of the original module.
"""

from __future__ import annotations

import sys
import types
from typing import Any

from src.studio import common as _common
from src.studio import html as _html
from src.studio import rendering as _rendering
from src.studio import security as _security
from src.studio import server as _server
from src.studio import service as _service
from src.studio import storage as _storage
from src.studio.common import (
    BUFFER_TARGET_DAYS,
    CONFIG_MARKER,
    DEFAULT_STUDIO_DIR,
    DEFAULT_STUDIO_PORT,
    MAX_GENERATE_COUNT,
    MAX_REQUEST_BYTES,
    PREVIOUS_COVER_FILENAME,
    DraftGenerator,
    LocalArtworksProvider,
    OnApproveCallback,
    PublishedIdsProvider,
    ReplacementProvider,
    StudioError,
)
from src.studio.html import render_studio_html
from src.studio.server import create_studio_server
from src.studio.service import CarouselStudioService

__all__ = [
    "BUFFER_TARGET_DAYS",
    "CONFIG_MARKER",
    "DEFAULT_STUDIO_DIR",
    "DEFAULT_STUDIO_PORT",
    "MAX_GENERATE_COUNT",
    "MAX_REQUEST_BYTES",
    "PREVIOUS_COVER_FILENAME",
    "CarouselStudioService",
    "DraftGenerator",
    "LocalArtworksProvider",
    "OnApproveCallback",
    "PublishedIdsProvider",
    "ReplacementProvider",
    "StudioError",
    "create_studio_server",
    "render_studio_html",
]

_IMPLEMENTATION_MODULES: tuple[types.ModuleType, ...] = (
    _common,
    _storage,
    _rendering,
    _service,
    _html,
    _security,
    _server,
)

# Re-export private helpers and imported collaborators too (e.g. ``_atomic_write_json``,
# ``render_cover_slide``) so existing ``module.attr`` lookups and patches keep working.
for _module in _IMPLEMENTATION_MODULES:
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals().setdefault(_name, _value)
del _module, _name, _value


class _CompatModule(types.ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for module in _IMPLEMENTATION_MODULES:
            if name in vars(module):
                setattr(module, name, value)


sys.modules[__name__].__class__ = _CompatModule
