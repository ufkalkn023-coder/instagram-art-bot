"""Zero-conflict runtime mount connecting Cover Lab (/cover-lab) alongside existing Carousel Studio.

Leaves `src/carousel_studio_server.py` 100% untouched so parallel branches never conflict,
while enforcing loopback Host, Content-Type, Origin, and CSRF token checks on all Cover Lab routes.
"""

from __future__ import annotations

import secrets
from http.server import HTTPServer
from urllib.parse import parse_qs, urlsplit

from src.cover_lab.studio_server import dispatch_cover_lab_get, dispatch_cover_lab_post
from src.cover_lab.studio_service import CoverLabService


def attach_cover_lab_routes(
    studio_server: HTTPServer,
    cover_lab_service: CoverLabService | None = None,
) -> HTTPServer:
    """Wrap an existing Carousel Studio HTTPServer handler class to mount `/cover-lab` securely."""
    svc = cover_lab_service or CoverLabService()
    csrf_token = secrets.token_urlsafe(24)
    orig_cls = studio_server.RequestHandlerClass

    class MountedStudioHandler(orig_cls):  # type: ignore[valid-type, misc]
        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if (
                parsed.path in ("/cover-lab", "/cover-lab/")
                or parsed.path.startswith("/api/cover-lab/")
            ) and dispatch_cover_lab_get(
                self, svc, parsed.path, parse_qs(parsed.query), csrf_token=csrf_token
            ):
                return
            super().do_GET()

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/api/cover-lab/") and dispatch_cover_lab_post(
                self, svc, parsed.path, csrf_token=csrf_token
            ):
                return
            super().do_POST()

    studio_server.RequestHandlerClass = MountedStudioHandler
    studio_server.cover_lab_service = svc  # type: ignore[attr-defined]
    studio_server.cover_lab_token = csrf_token  # type: ignore[attr-defined]
    return studio_server
