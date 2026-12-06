"""Request security for the loopback Studio: Host allowlist, Origin check, and CSRF token."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Mapping

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def new_csrf_token() -> str:
    """Return a fresh per-server CSRF token embedded into the served page."""
    return secrets.token_urlsafe(32)


def host_allowed(host_header: str | None, port: int) -> bool:
    """Accept only the loopback Host values for this server's port (DNS-rebinding guard)."""
    return host_header in {
        f"127.0.0.1:{port}",
        f"localhost:{port}",
    }


def post_request_allowed(headers: Mapping[str, str], port: int, token: str) -> bool:
    """Validate Host, same-origin Origin, and the CSRF token for a state-changing request."""
    host = headers.get("Host", "")
    supplied = headers.get("X-Artfolio-Studio") or headers.get("X-CSRF-Token") or ""
    return not (
        not host_allowed(headers.get("Host"), port)
        or headers.get("Origin") != f"http://{host}"
        or not supplied.isascii()
        or not hmac.compare_digest(supplied, token)
    )
