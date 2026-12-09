"""Tests for standalone Cover Lab loopback server, security hardening, REST API, and Studio mount."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from src.cover_lab.second_brain import CoverLabSecondBrain
from src.cover_lab.design_system import CoverDesignSystem
from src.cover_lab.studio_mount import attach_cover_lab_routes
from src.cover_lab.studio_server import create_cover_lab_server
from src.cover_lab.studio_service import CoverLabService


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _post_json(
    url: str,
    payload: dict,
    *,
    token: str = "",
    content_type: str = "application/json",
    extra_headers: dict[str, str] | None = None,
) -> dict:
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": content_type}
    if token:
        headers["X-Cover-Lab-Token"] = token
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def test_cover_lab_server_rejects_non_loopback_host(tmp_path: Path) -> None:
    svc = CoverLabService(
        second_brain=CoverLabSecondBrain(state_path=tmp_path / "sb.json"),
        output_dir=tmp_path / "out",
    )
    with pytest.raises(ValueError):
        create_cover_lab_server(svc, host="0.0.0.0", port=0)


def test_cover_lab_server_end_to_end_generate_preview_feedback_and_security(tmp_path: Path) -> None:
    svc = CoverLabService(
        second_brain=CoverLabSecondBrain(state_path=tmp_path / "sb.json"),
        output_dir=tmp_path / "out",
    )
    server = create_cover_lab_server(svc, host="127.0.0.1", port=0)
    token = server.cover_lab_token  # type: ignore[attr-defined]
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. UI HTML embeds CSRF token & XSS escaping helper
        with urllib.request.urlopen(f"{base}/cover-lab", timeout=10) as r:
            html = r.read().decode("utf-8")
            assert r.status == 200
            assert r.headers.get("X-Content-Type-Options") == "nosniff"
            assert "Artfolio Cover Lab" in html
            assert "function esc(val)" in html
            assert token in html

        # 2. Bad limit returns HTTP 400 cleanly instead of crashing
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/api/cover-lab/artworks?limit=notanumber", timeout=10)
        assert exc_info.value.code == 400

        # 3. Missing CSRF token or non-JSON Content-Type rejected on POST
        with pytest.raises(urllib.error.HTTPError) as exc_csrf:
            _post_json(f"{base}/api/cover-lab/feedback", {"cover_id": "missing"}, token="")
        assert exc_csrf.value.code == 403

        with pytest.raises(urllib.error.HTTPError) as exc_ctype:
            _post_json(
                f"{base}/api/cover-lab/feedback",
                {"cover_id": "missing"},
                token=token,
                content_type="text/plain",
            )
        assert exc_ctype.value.code == 415

        # 4. Unknown cover_id feedback returns HTTP 404
        with pytest.raises(urllib.error.HTTPError) as exc_404:
            _post_json(f"{base}/api/cover-lab/feedback", {"cover_id": "does-not-exist", "vote": "like"}, token=token)
        assert exc_404.value.code == 404

        # 5. Explicit invalid artwork_id fails closed (HTTP 400, no silent substitution)
        with pytest.raises(urllib.error.HTTPError) as exc_art:
            _post_json(
                f"{base}/api/cover-lab/generate",
                {"topic_title": "Test", "artwork_id": "nonexistent_artwork_999999"},
                token=token,
            )
        assert exc_art.value.code == 400

        # 6. Status & catalog
        status = _get_json(f"{base}/api/cover-lab/status")
        assert status["design_system"]["families_count"] == len(CoverDesignSystem.load().families)
        catalog = _get_json(f"{base}/api/cover-lab/catalog")
        # Disabled families (owner decision K2) are left out of the selectable catalog.
        ds_loaded = CoverDesignSystem.load()
        assert len(catalog["families"]) == sum(ds_loaded.is_selectable(f) for f in ds_loaded.families)
        assert "sy_generative_form" not in {f["id"] for f in catalog["families"]}

        # 7. Generate cover via authenticated API
        gen = _post_json(
            f"{base}/api/cover-lab/generate",
            {
                "topic_title": "Solitude by the Window",
                "headline": "Quiet Light at Dusk",
                "family_id": "color_block",
            },
            token=token,
        )
        cover = gen["cover"]
        cid = cover["cover_id"]
        assert cover["qa_passed"] is True
        assert cover["family_id"] == "color_block"

        # 8. Fetch PNG directly
        with urllib.request.urlopen(f"{base}/api/cover-lab/covers/{cid}.png", timeout=10) as r:
            png_bytes = r.read()
            assert r.status == 200
            assert r.headers.get("X-Content-Type-Options") == "nosniff"
            assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"

        # 9. Submit feedback and verify Second Brain weight updates live
        fb_res = _post_json(
            f"{base}/api/cover-lab/feedback",
            {
                "cover_id": cid,
                "vote": "like",
                "rating": 5,
                "favorite": True,
                "note": "Clean vermilion negative space </textarea><script>alert(1)</script>",
            },
            token=token,
        )
        assert fb_res["cover_feedback"]["vote"] == "like"
        assert fb_res["cover_feedback"]["favorite"] is True
        assert fb_res["second_brain"]["family_weights"]["color_block"] > 0

        # 10. Voting on a prototype cover absent from fresh state["covers"] still updates weights
        protos = [c for c in _get_json(f"{base}/api/cover-lab/covers")["covers"] if str(c["cover_id"]).startswith("proto-")]
        if protos:
            p = protos[0]
            p_fb = _post_json(
                f"{base}/api/cover-lab/feedback",
                {"cover_id": p["cover_id"], "vote": "like", "rating": 5},
                token=token,
            )
            assert p_fb["recorded"]["family_id"] == p["family_id"]
            assert p_fb["second_brain"]["family_weights"][p["family_id"]] > 0
    finally:
        server.shutdown()
        server.server_close()
        svc.close()


def test_zero_conflict_studio_mount_preserves_existing_routes(tmp_path: Path) -> None:
    from src.carousel_studio_server import CarouselStudioService, create_studio_server

    studio_svc = CarouselStudioService(studio_dir=tmp_path / "studio")
    studio_srv = create_studio_server(studio_svc, port=0)
    cl_svc = CoverLabService(
        second_brain=CoverLabSecondBrain(state_path=tmp_path / "sb.json"),
        output_dir=tmp_path / "cl_out",
    )
    attach_cover_lab_routes(studio_srv, cl_svc)
    port = studio_srv.server_address[1]
    thread = threading.Thread(target=studio_srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # Existing Studio status route untouched
        st = _get_json(f"{base}/api/status")
        assert isinstance(st, dict)
        # Isolated Cover Lab route mounted cleanly alongside
        cl_st = _get_json(f"{base}/api/cover-lab/status")
        assert cl_st["design_system"]["compositions_count"] == len(CoverDesignSystem.load().compositions)
        # Mounted POST still enforces CSRF token
        with pytest.raises(urllib.error.HTTPError) as exc_csrf:
            _post_json(f"{base}/api/cover-lab/feedback", {"cover_id": "x"}, token="")
        assert exc_csrf.value.code == 403
    finally:
        studio_srv.shutdown()
        studio_srv.server_close()
        cl_svc.close()
