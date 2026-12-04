"""Tests for the 1-page local Carousel Studio loopback HTTP server."""

from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path

import pytest
from PIL import Image

from src.carousel_copy import CarouselCopyBundle
from src.carousel_studio_server import CarouselStudioService, create_studio_server


def _make_source_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (600, 750)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=92)
    return path


def _make_sample_artworks(root: Path, prefix: str = "art", count: int = 4) -> list[dict]:
    palette = [
        (164, 72, 58),
        (58, 102, 148),
        (82, 132, 92),
        (178, 138, 62),
        (124, 84, 136),
    ]
    artworks: list[dict] = []
    for idx in range(1, count + 1):
        img_path = _make_source_image(
            root / f"{prefix}_{idx}.jpg",
            palette[(idx - 1) % len(palette)],
        )
        artworks.append(
            {
                "id": f"met:{prefix}-{idx}",
                "title": f"Study Number {idx}",
                "artist": f"Artist {idx}",
                "year": f"18{80 + idx}",
                "medium": "Oil on canvas",
                "museum": "The Metropolitan Museum of Art",
                "image_path": str(img_path),
            }
        )
    return artworks


def _make_valid_bundle(theme_title: str = "Quiet Light Across Rooms") -> CarouselCopyBundle:
    return CarouselCopyBundle(
        cover_headline=theme_title,
        opening_hook="Four museum paintings compared side by side.",
        narrative_paragraph=(
            "Drawn from The Metropolitan Museum of Art, these works show how artists "
            "balance shadow, framing, and brushwork in oil on canvas."
        ),
        closing_question="Which composition holds your eye longest?",
        hashtags=["#ArtHistory", "#MuseumArt", "#OilPainting", "#Artfolio"],
        seo_keywords=["quiet light", "oil on canvas", "museum collection"],
    )


def _start_test_server(service: CarouselStudioService):
    server = create_studio_server(service, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _request(
    port: int,
    method: str,
    path: str,
    *,
    host: str | None = None,
    origin: str | None = None,
    token: str | None = None,
    body: dict | None = None,
    raw_body: bytes | None = None,
    content_type: str = "application/json",
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers: dict[str, str] = {}
    actual_host = host if host is not None else f"127.0.0.1:{port}"
    headers["Host"] = actual_host
    if origin is not None:
        headers["Origin"] = origin
    if token is not None:
        headers["X-Artfolio-Studio"] = token
    payload_bytes = b""
    if raw_body is not None:
        payload_bytes = raw_body
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(payload_bytes))
    elif body is not None:
        payload_bytes = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(payload_bytes))
    conn.request(method, path, body=payload_bytes if method == "POST" else None, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    resp_headers = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, resp_headers, data


def _extract_csrf_token(html_bytes: bytes) -> str:
    html = html_bytes.decode("utf-8")
    match = re.search(
        r'<script id="studio-config" type="application/json">(.*?)</script>',
        html,
        re.S,
    )
    assert match is not None, "Missing studio-config JSON script tag in GET /"
    config = json.loads(match.group(1))
    assert isinstance(config.get("token"), str) and len(config["token"]) >= 20
    return config["token"]


def _make_stub_generator(source_root: Path):
    calls: list[dict] = []

    def generator(
        *,
        use_gemini: bool = False,
        theme_title: str = "",
        exclude_ids: set[str] | None = None,
    ) -> dict:
        idx = len(calls) + 1
        calls.append({"use_gemini": use_gemini, "theme_title": theme_title, "exclude_ids": set(exclude_ids or ())})
        artworks = _make_sample_artworks(source_root / f"batch_{idx}", prefix=f"gen{idx}", count=4)
        headline = theme_title or f"Quiet Rooms Study {idx}"
        return {
            "theme_title": headline,
            "artworks": artworks,
            "copy_bundle": _make_valid_bundle(headline),
        }

    return generator, calls


def test_rejects_non_loopback_host_and_missing_csrf_token(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        # 1. Valid GET / returns HTML with strict security headers and CSRF token
        status, headers, body = _request(port, "GET", "/")
        assert status == 200
        assert headers["cache-control"] == "no-store"
        assert headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in headers["content-security-policy"]
        token = _extract_csrf_token(body)

        # 2. Non-loopback Host header is rejected on GET and POST
        status, _, _ = _request(port, "GET", "/", host="evil.example.com:8080")
        assert status == 403
        status, _, _ = _request(
            port,
            "POST",
            "/api/generate",
            host="evil.example.com:8080",
            origin="http://evil.example.com:8080",
            token=token,
            body={"count": 1, "use_gemini": False},
        )
        assert status == 403

        # 3. Missing or invalid CSRF token on POST is rejected
        status, _, _ = _request(
            port,
            "POST",
            "/api/generate",
            origin=f"http://127.0.0.1:{port}",
            token=None,
            body={"count": 1, "use_gemini": False},
        )
        assert status == 403
        status, _, _ = _request(
            port,
            "POST",
            "/api/generate",
            origin=f"http://127.0.0.1:{port}",
            token="wrong-token",
            body={"count": 1, "use_gemini": False},
        )
        assert status == 403

        # 4. Cross-origin POST with valid token is rejected
        status, _, _ = _request(
            port,
            "POST",
            "/api/generate",
            origin="http://evil.example.com",
            token=token,
            body={"count": 1, "use_gemini": False},
        )
        assert status == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_approve_runs_preflight_and_blocks_invalid_package(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    published_ids: set[str] = set()
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=generator,
        published_ids_provider=lambda: set(published_ids),
    )
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        # Create a valid draft via POST /api/generate
        status, _, data = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(data)["generated"][0]
        pkg_id = pkg["id"]

        # Corrupt the package by marking one of its artworks as already published
        published_ids.add(pkg["artworks"][0]["id"])
        status, _, err_data = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 422
        err_payload = json.loads(err_data)
        assert err_payload["preflight"]["passed"] is False
        assert any("already_published_artwork" in e for e in err_payload["violations"])
        assert service.get_package(pkg_id)["status"] == "draft"

        # Clear published conflict -> approve now succeeds and marks sync_ready
        published_ids.clear()
        status, _, ok_data = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 200
        approved = json.loads(ok_data)
        assert approved["status"] == "approved"
        assert approved["sync_ready"] is True
        assert approved["preflight"]["passed"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_remove_and_reorder_slide_updates_caption_credit_order_atomically(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, data = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(data)["generated"][0]
        pkg_id = pkg["id"]
        original_ids = [a["id"] for a in pkg["artworks"]]
        assert len(original_ids) == 4
        assert len(pkg["slides"]) == 5  # 1 cover + 4 artworks

        # 1. Remove the second artwork -> 3 artworks & 4 slides remain; credits renumbered 1..3
        removed_id = original_ids[1]
        status, _, data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/slides",
            origin=origin,
            token=token,
            body={"action": "remove", "artwork_id": removed_id},
        )
        assert status == 200
        updated = json.loads(data)
        remaining_ids = [a["id"] for a in updated["artworks"]]
        assert remaining_ids == [original_ids[0], original_ids[2], original_ids[3]]
        assert len(updated["slides"]) == 4
        assert updated["preflight"]["passed"] is True
        assert "Study Number 2" not in updated["caption"]
        assert "1. Artist 1, Study Number 1" in updated["caption"]
        assert "2. Artist 3, Study Number 3" in updated["caption"]
        assert "3. Artist 4, Study Number 4" in updated["caption"]

        # 2. Attempting to remove another artwork (leaving < 3) is blocked with 400
        status, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/slides",
            origin=origin,
            token=token,
            body={"action": "remove", "artwork_id": remaining_ids[0]},
        )
        assert status == 400
        assert len(service.get_package(pkg_id)["artworks"]) == 3

        # 3. Reorder the 3 remaining artworks -> slides & caption credits match new order atomically
        reordered_ids = [remaining_ids[2], remaining_ids[0], remaining_ids[1]]
        status, _, data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/slides",
            origin=origin,
            token=token,
            body={"action": "reorder", "order": reordered_ids},
        )
        assert status == 200
        reordered = json.loads(data)
        assert [a["id"] for a in reordered["artworks"]] == reordered_ids
        assert reordered["preflight"]["passed"] is True
        caption = reordered["caption"]
        pos_4 = caption.index("1. Artist 4, Study Number 4")
        pos_1 = caption.index("2. Artist 1, Study Number 1")
        pos_3 = caption.index("3. Artist 3, Study Number 3")
        assert pos_4 < pos_1 < pos_3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_toggle_style_rerenders_cover_and_slides_with_new_palette(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, data = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(data)["generated"][0]
        pkg_id = pkg["id"]
        assert pkg["palette"] == "light"
        assert pkg["cover_template"] == "hero_triptych"

        slides_dir = service.package_slides_dir(pkg_id)
        with Image.open(slides_dir / pkg["slides"][0]) as cover_before:
            light_cover_corner = cover_before.getpixel((5, 5))
        with Image.open(slides_dir / pkg["slides"][1]) as inner_before:
            light_inner_corner = inner_before.getpixel((5, 5))
        assert sum(light_cover_corner) / 3 > 220
        assert sum(light_inner_corner) / 3 > 220

        # Toggle to dark palette + split_duo cover template
        status, _, data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/style",
            origin=origin,
            token=token,
            body={"cover_template": "split_duo", "palette": "dark"},
        )
        assert status == 200
        styled = json.loads(data)
        assert styled["palette"] == "dark"
        assert styled["cover_template"] == "split_duo"
        assert styled["preflight"]["passed"] is True

        with Image.open(slides_dir / styled["slides"][0]) as cover_after:
            dark_cover_corner = cover_after.getpixel((5, 5))
            assert cover_after.size == (1080, 1350)
        with Image.open(slides_dir / styled["slides"][1]) as inner_after:
            dark_inner_corner = inner_after.getpixel((5, 5))
            assert inner_after.size == (1080, 1350)

        assert sum(dark_cover_corner) / 3 < 50
        assert sum(dark_inner_corner) / 3 < 50
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_reject_generates_replacement_draft(tmp_path: Path) -> None:
    generator, calls = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, data = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        original = json.loads(data)["generated"][0]
        original_id = original["id"]
        assert len(calls) == 1

        status, _, data = _request(
            port,
            "POST",
            f"/api/packages/{original_id}/reject",
            origin=origin,
            token=token,
            body={},
        )
        assert status == 200
        payload = json.loads(data)
        assert payload["rejected"]["id"] == original_id
        assert payload["rejected"]["status"] == "rejected"
        replacement = payload["replacement"]
        assert replacement["id"] != original_id
        assert replacement["status"] == "draft"
        assert replacement["preflight"]["passed"] is True
        assert payload["rejected"]["replaced_by"] == replacement["id"]
        assert len(calls) == 2
        assert calls[1]["use_gemini"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_generate_enforces_explicit_use_gemini_opt_in_and_status_endpoint(tmp_path: Path) -> None:
    generator, calls = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=generator,
        next_scheduled_slot="2026-12-05T15:00:00+00:00",
        last_published={"id": "pub-001", "theme_title": "Dutch Interiors", "published_at": "2026-12-04T15:00:00+00:00"},
    )
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        # Default generate omits use_gemini -> MUST pass False
        status, _, _ = _request(port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1})
        assert status == 201
        assert calls[-1]["use_gemini"] is False

        # Non-boolean use_gemini is rejected
        status, _, _ = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": "yes"}
        )
        assert status == 400

        # Explicit True opt-in is forwarded
        status, _, _ = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": True}
        )
        assert status == 201
        assert calls[-1]["use_gemini"] is True

        # GET /api/status returns buffer count, next slot, last published, and error state
        status, _, status_bytes = _request(port, "GET", "/api/status")
        assert status == 200
        status_payload = json.loads(status_bytes)
        assert status_payload["approved_count"] == 0
        assert status_payload["buffer_target"] == 7
        assert status_payload["draft_count"] == 2
        assert status_payload["next_scheduled_slot"] == "2026-12-05T15:00:00+00:00"
        assert status_payload["last_published"]["id"] == "pub-001"
        assert status_payload["error"] is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_mutating_approved_package_unconditionally_demotes_to_draft(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    pkg = service.generate_drafts(count=1, use_gemini=False)[0]
    pkg_id = pkg["id"]

    approved = service.approve_package(pkg_id)
    assert approved["status"] == "approved"
    assert approved["sync_ready"] is True
    assert approved["approved_at"] is not None

    # Style change keeps preflight passing, yet MUST demote back to draft.
    styled = service.update_style(pkg_id, {"cover_template": "split_duo", "palette": "dark"})
    assert styled["preflight"]["passed"] is True
    assert styled["status"] == "draft"
    assert styled["sync_ready"] is False
    assert styled["approved_at"] is None

    # Re-approve, then mutate slides (reorder) -> MUST demote back to draft.
    approved2 = service.approve_package(pkg_id)
    assert approved2["status"] == "approved"
    reordered = service.update_slides(pkg_id, {"action": "reorder", "from_index": 0, "to_index": 1})
    assert reordered["preflight"]["passed"] is True
    assert reordered["status"] == "draft"
    assert reordered["sync_ready"] is False
    assert reordered["approved_at"] is None


def test_studio_batch_repeat_guard_post_filter_remove_and_js_error_handling(tmp_path: Path) -> None:
    generator, calls = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)

    batch = service.generate_drafts(count=2, use_gemini=False)
    assert len(batch) == 2
    assert len(calls) == 2
    first_ids = {art["id"] for art in batch[0]["artworks"]}
    assert first_ids.issubset(calls[1]["exclude_ids"])

    # Post-filter remove guard: if duplicate IDs exist in a 4-item list, remove ONLY first match
    pkg_id = batch[0]["id"]
    manifest_path = service._manifest_path(pkg_id)
    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_manifest["artworks"][1]["id"] = raw_manifest["artworks"][0]["id"]
    manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")

    # Removing duplicated artwork ID removes only 1 occurrence (leaving 3 artworks)
    updated = service.update_slides(
        pkg_id, {"action": "remove", "artwork_id": raw_manifest["artworks"][0]["id"]}
    )
    assert len(updated["artworks"]) == 3

    # Verify HTML inline JS wraps apiPost calls in try/catch/finally with busy button disabling
    server, thread = _start_test_server(service)
    try:
        status, _, body = _request(server.server_port, "GET", "/")
        assert status == 200
        html = body.decode("utf-8")
        assert "setActionBusy" in html
        assert "try {" in html
        assert "catch (err)" in html
        assert "finally {" in html
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_scripts_studio_real_generator_offline_and_on_approve_queue_wiring(tmp_path: Path) -> None:
    from scripts.studio import build_studio_draft_generator, build_studio_on_approve
    from src.feed_queue import PreparedFeedQueue

    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    artworks_rows = []
    for idx in range(1, 5):
        img_path = _make_source_image(pool_dir / f"pool_{idx}.jpg", (40 * idx, 80, 120), size=(1200, 1500))
        artworks_rows.append(
            {
                "canonical_id": f"met_studio_{idx}",
                "source": "met",
                "title": f"Studio Light {idx}",
                "artist": f"Artist {idx}",
                "date": f"188{idx}",
                "medium": "Oil on canvas",
                "institution": "The Metropolitan Museum of Art",
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "image_path": str(img_path),
                "width": 1200,
                "height": 1500,
            }
        )
    (pool_dir / "pool_index.json").write_text(json.dumps({"artworks": artworks_rows}), encoding="utf-8")

    queue_dir = tmp_path / "queue"
    published_ids: set[str] = set()
    generator = build_studio_draft_generator(
        pool_dir,
        published_ids_provider=lambda: set(published_ids),
        fetcher=lambda *a, **k: pytest.fail("Should not fetch online when local pool suffices"),
    )
    on_approve = build_studio_on_approve(queue_dir, use_r2=False)

    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=generator,
        published_ids_provider=lambda: set(published_ids),
        on_approve=on_approve,
    )
    draft = service.generate_drafts(count=1, use_gemini=False)[0]
    assert draft["preflight"]["passed"] is True
    assert len(draft["slides"]) == len(draft["artworks"]) + 1

    approved = service.approve_package(draft["id"])
    assert approved["status"] == "approved"

    queue = PreparedFeedQueue(queue_dir)
    claim = queue.claim_approved_or_fallback(protected_ids=set(), owner="studio-test")
    assert claim is not None
    assert claim.approval_status == "approved"
    assert claim.content.is_composite_cover is True
    assert len(claim.content.artworks) == len(draft["artworks"])
    assert len(claim.content.media_paths) == len(draft["artworks"]) + 1

    # Verify --r2 wiring via r2_queue_factory + offline pool/fetcher error resilience
    from scripts.studio import parse_args
    from src.carousel_studio_server import StudioError
    from tests.test_r2_feed_queue import MemoryS3
    from src.publication_state import StateConfiguration
    from src.r2_feed_queue import R2PreparedFeedQueue

    parsed = parse_args(["--r2"])
    assert parsed.r2 is True

    offline_gen = build_studio_draft_generator(
        tmp_path / "missing-pool",
        fetcher=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network offline")),
    )
    with pytest.raises(StudioError) as exc_info:
        offline_gen(use_gemini=False)
    assert exc_info.value.status == 503

    r2_client = MemoryS3()
    r2_on_approve = build_studio_on_approve(
        tmp_path / "queue-r2",
        use_r2=True,
        r2_queue_factory=lambda path: R2PreparedFeedQueue(
            path,
            client=r2_client,
            config=StateConfiguration("account", "state-bucket", "k", "s"),
        ),
    )
    service_r2 = CarouselStudioService(
        tmp_path / "studio-r2",
        draft_generator=generator,
        on_approve=r2_on_approve,
    )
    draft_r2 = service_r2.generate_drafts(count=1, use_gemini=False)[0]
    approved_r2 = service_r2.approve_package(draft_r2["id"])
    assert approved_r2["status"] == "approved"
    remote_check = R2PreparedFeedQueue(
        tmp_path / "check-r2",
        client=r2_client,
        config=StateConfiguration("account", "state-bucket", "k", "s"),
    )
    r2_claim = remote_check.claim_approved_or_fallback(protected_ids=set(), owner="r2-studio-test")
    assert r2_claim is not None
    assert r2_claim.approval_status == "approved"
    assert r2_claim.content.is_composite_cover is True
