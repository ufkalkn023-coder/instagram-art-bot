"""Loopback-only 1-page local browser Studio for Artfolio carousel review and generation.

Modules:
    common     constants, callback types, StudioError, identifier validators
    storage    manifest (de)serialization and atomic file-state helpers
    rendering  slide rendering into a package's slides directory
    service    CarouselStudioService (file-backed package state and review actions)
    html       the self-contained single-page Studio UI
    security   Host allowlist, Origin check, CSRF token, response CSP
    server     create_studio_server (HTTP routing)
"""

from src.studio.common import DEFAULT_STUDIO_DIR, DEFAULT_STUDIO_PORT, StudioError
from src.studio.html import render_studio_html
from src.studio.server import create_studio_server
from src.studio.service import CarouselStudioService

__all__ = [
    "DEFAULT_STUDIO_DIR",
    "DEFAULT_STUDIO_PORT",
    "CarouselStudioService",
    "StudioError",
    "create_studio_server",
    "render_studio_html",
]
