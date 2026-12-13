"""Loopback-only HTTP server and request routing for the Carousel Studio."""

from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from src.studio.common import (
    CONFIG_MARKER,
    DEFAULT_STUDIO_PORT,
    MAX_REQUEST_BYTES,
    StudioError,
    logger,
)
from src.studio.html import render_studio_html
from src.studio.security import (
    CONTENT_SECURITY_POLICY,
    host_allowed,
    new_csrf_token,
    post_request_allowed,
)
from src.studio.service import CarouselStudioService


def create_studio_server(
    service: CarouselStudioService,
    *,
    port: int = DEFAULT_STUDIO_PORT,
) -> HTTPServer:
    """Create a loopback-only HTTPServer for the local Carousel Studio."""
    token = new_csrf_token()
    html_template = render_studio_html()

    class StudioHandler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # Never log request paths, tokens, or headers.
            pass

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            self._send(
                status,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def _host_allowed(self) -> bool:
            return host_allowed(self.headers.get("Host"), self.server.server_port)

        def _verify_post_security(self) -> bool:
            if not post_request_allowed(self.headers, self.server.server_port, token):
                self._json(403, {"error": "Forbidden: invalid host, origin, or CSRF token."})
                return False
            return True

        def _read_json_body(self) -> dict[str, Any] | None:
            length_header = self.headers.get("Content-Length", "")
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if (
                self.headers.get("Transfer-Encoding")
                or content_type != "application/json"
                or not length_header.isdecimal()
                or not (1 <= int(length_header) <= MAX_REQUEST_BYTES)
            ):
                self._json(400, {"error": "Invalid JSON request body."})
                return None
            try:
                raw = self.rfile.read(int(length_header))
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError, OSError):
                self._json(400, {"error": "Malformed JSON payload."})
                return None
            if not isinstance(parsed, dict):
                self._json(400, {"error": "JSON payload must be an object."})
                return None
            return parsed

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._json(403, {"error": "Forbidden: use the local loopback Studio URL."})
                return
            parsed_url = urlsplit(self.path)
            path = parsed_url.path
            query = parse_qs(parsed_url.query)
            try:
                if path in {"/", "/index.html"}:
                    config_tag = (
                        '<script id="studio-config" type="application/json">'
                        + json.dumps({"token": token})
                        + "</script>"
                    )
                    page = html_template.replace(CONFIG_MARKER, config_tag, 1).encode("utf-8")
                    self._send(200, page, "text/html; charset=utf-8")
                    return

                if path == "/api/status":
                    self._json(200, service.get_status())
                    return

                if path == "/api/preference-suggestions":
                    self._json(200, service.get_preference_suggestions())
                    return

                if path == "/api/topics":
                    category_vals = query.get("category")
                    category = category_vals[0].strip() if category_vals and category_vals[0].strip() else None
                    limit_vals = query.get("limit")
                    limit = 30
                    if limit_vals and limit_vals[0].strip():
                        raw_limit = limit_vals[0].strip()
                        if not raw_limit.isdecimal():
                            raise StudioError(400, "limit must be a positive integer.")
                        limit = int(raw_limit)
                    topics = service.list_topics(category=category, limit=limit)
                    self._json(200, {"topics": topics, "count": len(topics)})
                    return

                if path == "/api/grid":
                    grid_bytes = service.render_grid_preview()
                    self._send(200, grid_bytes, "image/jpeg")
                    return

                if path == "/api/packages":
                    self._json(200, {"packages": service.list_packages()})
                    return

                if path == "/api/cover-design/catalog":
                    self._json(200, service.cover_design_catalog())
                    return

                option_match = re.fullmatch(r"/api/packages/([^/]+)/cover-options/([^/]+)", path)
                if option_match:
                    option_path = service.get_cover_option_path(
                        unquote(option_match.group(1)), unquote(option_match.group(2))
                    )
                    self._send(200, option_path.read_bytes(), "image/jpeg")
                    return

                review_match = re.fullmatch(r"/api/packages/([^/]+)/review-cover", path)
                if review_match:
                    cover_bytes = service.render_review_cover(unquote(review_match.group(1)))
                    self._send(200, cover_bytes, "image/jpeg")
                    return

                prev_cover_match = re.fullmatch(r"/api/packages/([^/]+)/previous-cover", path)
                if prev_cover_match:
                    cover_bytes = service.get_previous_cover(unquote(prev_cover_match.group(1)))
                    self._send(200, cover_bytes, "image/jpeg")
                    return

                slide_match = re.fullmatch(r"/api/packages/([^/]+)/slides/([^/]+)", path)
                if slide_match:
                    pkg_id = unquote(slide_match.group(1))
                    filename = unquote(slide_match.group(2))
                    slide_path = service.get_slide_path(pkg_id, filename)
                    ctype = "image/png" if slide_path.suffix.lower() == ".png" else "image/jpeg"
                    self._send(200, slide_path.read_bytes(), ctype)
                    return

                pkg_match = re.fullmatch(r"/api/packages/([^/]+)", path)
                if pkg_match:
                    pkg_id = unquote(pkg_match.group(1))
                    self._json(200, service.get_package(pkg_id))
                    return

                self._json(404, {"error": "Not found."})
            except StudioError as error:
                self._json(error.status, error.payload)
            except Exception as error:
                logger.warning("studio_get_failed error_type=%s", type(error).__name__)
                self._json(500, {"error": "Internal studio error."})

        def do_POST(self) -> None:
            if not self._verify_post_security():
                return
            payload = self._read_json_body()
            if payload is None:
                return
            path = urlsplit(self.path).path
            try:
                if path == "/api/generate":
                    count = payload.get("count", 1)
                    use_gemini = payload.get("use_gemini", False)
                    theme_title = str(payload.get("theme_title") or "")
                    raw_topic_id = payload.get("topic_id")
                    topic_id = str(raw_topic_id).strip() if raw_topic_id is not None and str(raw_topic_id).strip() else None
                    raw_cover = payload.get("cover_template") or payload.get("cover_family")
                    cover_template = str(raw_cover) if raw_cover else None
                    raw_palette = payload.get("palette")
                    palette = str(raw_palette) if raw_palette else None
                    slide_style = str(payload.get("slide_style") or "auto")
                    raw_pinned = payload.get("pinned_ids")
                    if raw_pinned is not None and not (
                        isinstance(raw_pinned, list) and all(isinstance(x, str) for x in raw_pinned)
                    ):
                        raise StudioError(400, "pinned_ids must be a list of artwork ids.")
                    generated = service.generate_drafts(
                        count=count,
                        use_gemini=use_gemini,
                        theme_title=theme_title,
                        topic_id=topic_id,
                        cover_template=cover_template,  # type: ignore[arg-type]
                        palette=palette,  # type: ignore[arg-type]
                        slide_style=slide_style,  # type: ignore[arg-type]
                        pinned_ids=raw_pinned,
                    )
                    self._json(201, {"generated": generated, "count": len(generated)})
                    return

                action_match = re.fullmatch(
                    r"/api/packages/([^/]+)/(approve|reject|slides|style|regenerate|review-note|undo-cover"
                    r"|cover-alignment|cover-options|cover-option-select|cover-feedback|review-override|recheck)",
                    path,
                )
                if action_match:
                    pkg_id = unquote(action_match.group(1))
                    action = action_match.group(2)
                    if action == "cover-options":
                        self._json(200, service.generate_cover_options(pkg_id, payload))
                        return
                    if action == "cover-option-select":
                        self._json(200, service.select_cover_option(pkg_id, payload))
                        return
                    if action == "cover-alignment":
                        self._json(200, service.assess_cover_alignment(pkg_id, payload))
                        return
                    if action == "review-note":
                        self._json(200, service.update_review_note(pkg_id, payload))
                        return
                    if action == "undo-cover":
                        self._json(200, service.undo_cover(pkg_id, payload))
                        return
                    if action == "recheck":
                        self._json(200, service.recheck_package(pkg_id))
                        return
                    if action == "review-override":
                        self._json(200, service.override_review(pkg_id, payload))
                        return
                    if action == "approve":
                        self._json(200, service.approve_package(pkg_id))
                        return
                    if action == "reject":
                        self._json(200, service.reject_package(
                            pkg_id,
                            use_gemini=payload.get("use_gemini", False),
                            reasons=payload.get("reasons"),
                            note=payload.get("note", ""),
                            replace=payload.get("replace", True),
                        ))
                        return
                    if action == "cover-feedback":
                        self._json(200, service.record_cover_feedback(pkg_id, payload))
                        return
                    if action == "slides":
                        self._json(200, service.update_slides(pkg_id, payload))
                        return
                    if action == "style":
                        self._json(200, service.update_style(pkg_id, payload))
                        return
                    if action == "regenerate":
                        self._json(200, service.regenerate_package(pkg_id, payload))
                        return

                self._json(404, {"error": "Endpoint not found."})
            except StudioError as error:
                self._json(error.status, error.payload)
            except Exception as error:
                logger.warning("studio_post_failed error_type=%s", type(error).__name__)
                self._json(500, {"error": "Internal studio error."})

    server = HTTPServer(("127.0.0.1", port), StudioHandler)
    return server
