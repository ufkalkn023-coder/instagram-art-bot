"""Tests for the 1-page local Carousel Studio loopback HTTP server."""

from __future__ import annotations

import copy
import http.client
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src import gemini_ai
from src.carousel_copy import CarouselCopyBundle
from src.carousel_studio_server import CarouselStudioService, StudioError, create_studio_server
from tests._helpers import MODEL_COPY_AUDIT, confirm_manual_copy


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
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "is_public_domain": True,
                "inclusion_reason_en": f"Dated 18{80 + idx}, within the 1880-1890 span.",
                "inclusion_reason_tr": f"18{80 + idx} tarihli, 1880-1890 araliginda.",
            }
        )
    return artworks


_GOOD_SCORE_BREAKDOWN = {
    "curiosity": 13, "thematic_link": 17, "visual_appeal": 13, "originality": 8,
    "save_potential": 8, "share_potential": 8, "source_reliability": 14, "completeness": 5,
}


def _approvable_period_topic() -> dict:
    """A period topic the sample artworks (dated 1881-1885) verifiably belong to.

    Packages without a topic can no longer pass the editorial gate, so approval
    tests give their stub drafts a real, checkable topic.
    """
    breakdown = {
        "curiosity": 13, "thematic_link": 17, "visual_appeal": 13, "originality": 8,
        "save_potential": 8, "share_potential": 8, "source_reliability": 14, "completeness": 5,
    }
    return {
        "topic_id": "period_1880_1890_paintings",
        "title_en": "Paintings Made Between 1880 and 1890",
        "title_tr": "1880 ile 1890 Arasinda Yapilan Resimler",
        "category": "date_range_period",
        "format_type": "C",
        "description_en": "A chronological selection of verified museum paintings made between 1880 and 1890.",
        "description_tr": "1880 ile 1890 arasinda yapilan dogrulanmis muze resimleri.",
        "selection_criteria": {"year_range": [1880, 1890], "min_works": 3, "target_works": 5},
        "potential_sources": ["met"],
        "cover_family": "editorial_split",
        "palette": "warm_ivory",
        "score_breakdown": breakdown,
        "editorial_score": sum(breakdown.values()),
        "verification_status": "verified_ready",
    }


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
            "topic": _approvable_period_topic(),
            "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT),
        }

    return generator, calls


def test_cover_alignment_reviews_rendered_sequence_and_invalidates_after_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    draft, = service.generate_drafts()
    package_id = draft["id"]
    calls = []
    model_report = {
        "verdict": "revise",
        "hook_tr": "Başlık resimler arasındaki karşıtlığı saklıyor.",
        "slides": [
            {"slide_number": 3, "role": "payoff", "note_tr": "Bu slayt renk değişimini gösteriyor."},
            {"slide_number": 5, "role": "weak_link", "note_tr": "Son eser bu karşılaştırmayı dağıtıyor."},
        ],
        "recommendation_tr": "Başlıkta resimler arasındaki değişimi öne çıkar.",
        "suggested_headline_en": "The Room Turns Blue",
    }

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps(model_report))

    monkeypatch.setenv("GOOGLE_GEMINI_API_KEY", "test-placeholder")
    monkeypatch.setattr(gemini_ai.config, "GEMINI_ENABLED", True)
    monkeypatch.setattr(gemini_ai, "_create_client", lambda _: SimpleNamespace(
        models=SimpleNamespace(generate_content=generate_content), close=lambda: None,
    ))

    assert "cover_alignment" not in draft
    with pytest.raises(StudioError) as no_consent:
        service.assess_cover_alignment(package_id, {"revision": draft["revision"]})
    assert no_consent.value.status == 400
    assert not calls

    request = {"revision": draft["revision"], "use_gemini": True}
    original_renders = [service.get_slide_path(package_id, name).read_bytes() for name in draft["slides"]]
    report = service.assess_cover_alignment(package_id, request)
    assert report["cover_alignment"]["verdict"] == "revise"
    assert report["cover_alignment"]["images_reviewed"] == len(draft["slides"])
    assert report["copy_bundle"] == draft["copy_bundle"]
    assert report["status"] == "draft"
    assert original_renders == [service.get_slide_path(package_id, name).read_bytes() for name in draft["slides"]]
    contents = calls[0]["contents"]
    input_data = json.loads(contents[1])
    assert input_data["headline"] == draft["copy_bundle"]["cover_headline"]
    assert [entry["slide_number"] for entry in input_data["slides"]] == [1, 2, 3, 4, 5]
    assert [entry["artwork_id"] for entry in input_data["slides"][1:]] == [art["id"] for art in draft["artworks"]]
    assert [part.inline_data.mime_type for part in contents[3::2]] == ["image/jpeg"] * 5

    noted = service.update_review_note(package_id, {
        "revision": report["revision"], "scope": "cover", "note": "Try a shorter title.",
    })
    assert "cover_alignment" in noted
    service.assess_cover_alignment(package_id, {**request, "revision": noted["revision"]})
    assert len(calls) == 1

    changed = service.update_style(package_id, {
        "revision": noted["revision"], "cover_headline": "Evening Changes the Room",
    })
    assert changed["cover_alignment_stale"] is True
    assert "cover_alignment" not in changed
    with pytest.raises(StudioError) as stale:
        service.assess_cover_alignment(package_id, request)
    assert stale.value.status == 409
    assert len(calls) == 1

    model_report["slides"][0]["slide_number"] = 99
    with pytest.raises(StudioError) as invalid:
        service.assess_cover_alignment(package_id, {**request, "revision": changed["revision"]})
    assert invalid.value.status == 422
    assert service.get_package(package_id)["revision"] == changed["revision"]

    model_report["slides"][0]["slide_number"] = 3
    reviewed = service.assess_cover_alignment(package_id, {**request, "revision": changed["revision"]})
    reordered = service.update_slides(package_id, {
        "action": "reorder", "from_index": 0, "to_index": 1,
    })
    assert reviewed["copy_bundle"]["cover_headline"] == reordered["copy_bundle"]["cover_headline"]
    assert reordered["cover_alignment_stale"] is True
    assert "cover_alignment" not in reordered


def test_review_cover_replaces_only_cover_and_checks_revision(tmp_path: Path) -> None:
    cover, *artworks = _make_sample_artworks(tmp_path / "src", count=5)
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "artworks": artworks,
            "cover_artwork": cover,
            "copy_bundle": _make_valid_bundle(),
            "caption_tr": "Türkçe kontrol metni.",
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "slide_style": "artfolio_gallery",
        },
    )
    draft, = service.generate_drafts()
    package_id = draft["id"]
    paths = [service.get_slide_path(package_id, name) for name in draft["slides"]]
    before = [path.read_bytes() for path in paths]
    alternative = service.render_review_cover(package_id)
    assert alternative != before[0]
    assert draft["review_cover"]["template"] == "bold_accent"
    request = {"mode": "select_review_cover", "revision": draft["revision"]}
    updated = service.regenerate_package(package_id, request)

    assert updated["status"] == "draft"
    assert updated["cover_palette"] == "deep_burgundy"
    assert updated["palette"] == "charcoal"
    assert updated["caption"] == draft["caption"]
    assert updated["caption_tr"] == draft["caption_tr"]
    assert [path.read_bytes() for path in paths] == [alternative, *before[1:]]
    assert service.render_review_cover(package_id) == before[0]
    with pytest.raises(StudioError) as exc:
        service.regenerate_package(package_id, request)
    assert exc.value.status == 409


def test_review_note_is_saved_without_regenerating_or_approving(tmp_path: Path) -> None:
    generator, calls = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    draft, = service.generate_drafts()
    package_id = draft["id"]
    request = {"scope": "artworks", "note": "Check the last pairing.", "revision": draft["revision"]}
    stored = service.update_review_note(package_id, request)

    assert stored["status"] == "draft"
    assert stored["review_note"] == {"scope": "artworks", "note": "Check the last pairing."}
    assert stored["slides"] == draft["slides"]
    assert service.get_package(package_id)["review_note"] == stored["review_note"]
    assert len(calls) == 1
    with pytest.raises(StudioError) as exc:
        service.update_review_note(package_id, request)
    assert exc.value.status == 409
    cleared = service.update_review_note(package_id, {"scope": None, "revision": stored["revision"]})
    assert "review_note" not in cleared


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
                "title": f"The Moon over the Harbor {idx}",  # on topic for a pool motif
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

    # Publish gate: an offline template caption (awaiting_model) never reaches the queue.
    with pytest.raises(StudioError) as blocked:
        service.approve_package(draft["id"])
    assert blocked.value.payload["publish_gate"]["blocking_statuses"] == ["awaiting_model"]
    assert PreparedFeedQueue(queue_dir).claim_approved_or_fallback(protected_ids=set(), owner="gate") is None

    # A reviewer's hand-written copy is accepted only after approval re-validates it.
    edited = confirm_manual_copy(service, service.get_package(draft["id"]))
    assert edited["manual_copy"]["revalidated"] is False
    approved = service.approve_package(draft["id"])
    assert approved["status"] == "approved"
    stored = json.loads((tmp_path / "studio" / "packages" / draft["id"] / "manifest.json").read_text())
    assert stored["manual_copy"]["revalidated"] is True
    assert stored["publish_gate"]["editorial_status"] == "manual_copy_revalidated"

    queue = PreparedFeedQueue(queue_dir)
    claim = queue.claim_approved_or_fallback(protected_ids=set(), owner="studio-test")
    assert claim is not None
    assert claim.approval_status == "approved"
    assert claim.content.is_composite_cover is True
    assert len(claim.content.artworks) == len(draft["artworks"])
    assert len(claim.content.media_paths) == len(draft["artworks"]) + 1

    # Verify --r2 wiring via r2_queue_factory + offline pool/fetcher error resilience
    from scripts.studio import parse_args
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
    confirm_manual_copy(service_r2, draft_r2)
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


def test_cover_history_saves_previous_cover_and_undoes_without_touching_inner_copy_or_note(
    tmp_path: Path,
) -> None:
    cover, *artworks = _make_sample_artworks(tmp_path / "src", count=5)
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "artworks": artworks,
            "cover_artwork": cover,
            "copy_bundle": _make_valid_bundle(),
            "caption_tr": "Türkçe açıklama korunmalı.",
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "slide_style": "artfolio_gallery",
        },
    )
    draft, = service.generate_drafts()
    pkg_id = draft["id"]
    assert "previous_cover" not in draft
    with pytest.raises(StudioError) as missing_exc:
        service.get_previous_cover(pkg_id)
    assert missing_exc.value.status == 404

    noted = service.update_review_note(
        pkg_id,
        {"scope": "cover", "note": "Keep this note across cover undo.", "revision": draft["revision"]},
    )
    slide_paths = [service.get_slide_path(pkg_id, name) for name in noted["slides"]]
    original_bytes = [p.read_bytes() for p in slide_paths]

    switched = service.regenerate_package(
        pkg_id,
        {"mode": "select_review_cover", "revision": noted["revision"]},
    )
    switched_cover_bytes = slide_paths[0].read_bytes()
    assert switched_cover_bytes != original_bytes[0]
    assert switched["cover_template"] == "bold_accent"
    assert switched["cover_palette"] == "deep_burgundy"
    assert switched["previous_cover"]["cover_template"] == "classic_dark"
    assert switched["previous_cover"]["cover_palette"] == "charcoal"
    assert switched["previous_cover"]["url"].startswith(f"/api/packages/{pkg_id}/previous-cover?v=")
    assert service.get_previous_cover(pkg_id) == original_bytes[0]

    undone = service.undo_cover(pkg_id, {"revision": switched["revision"]})
    assert undone["status"] == "draft"
    assert undone["revision"] == switched["revision"] + 1
    assert undone["cover_template"] == "classic_dark"
    assert undone["cover_palette"] == "charcoal"
    assert undone["palette"] == "charcoal"
    assert undone["caption"] == noted["caption"]
    assert undone["caption_tr"] == noted["caption_tr"]
    assert undone["review_note"] == noted["review_note"]
    assert [p.read_bytes() for p in slide_paths] == original_bytes
    assert undone["previous_cover"]["cover_template"] == "bold_accent"
    assert undone["previous_cover"]["cover_palette"] == "deep_burgundy"
    assert service.get_previous_cover(pkg_id) == switched_cover_bytes
    assert undone["review_cover"]["template"] == "bold_accent"
    assert service.render_review_cover(pkg_id) == switched_cover_bytes


def test_cover_history_keeps_only_one_previous_cover_and_restores_cover_settings_consistently(
    tmp_path: Path,
) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    draft, = service.generate_drafts()
    pkg_id = draft["id"]
    pkg_dir = service._package_dir(pkg_id)

    # Add Turkish caption and review note that must never be modified by undo
    noted = service.update_style(pkg_id, {"caption_tr": "Türkçe metin sabit kalmalı."})
    noted = service.update_review_note(
        pkg_id,
        {"scope": "topic", "note": "Keep editorial note.", "revision": noted["revision"]},
    )
    slide_paths = [service.get_slide_path(pkg_id, name) for name in noted["slides"]]
    cover_a_bytes = slide_paths[0].read_bytes()

    # Change 1 (A -> B): template + palette + cover_headline change
    changed_b = service.update_style(
        pkg_id,
        {
            "cover_template": "split_duo",
            "palette": "dark",
            "cover_headline": "Night Rooms Study",
            "revision": noted["revision"],
        },
    )
    cover_b_bytes = slide_paths[0].read_bytes()
    inner_after_b = [p.read_bytes() for p in slide_paths[1:]]
    assert cover_b_bytes != cover_a_bytes
    assert changed_b["previous_cover"]["cover_template"] == "hero_triptych"
    assert changed_b["previous_cover"]["cover_palette"] == "light"
    assert changed_b["previous_cover"]["cover_headline"] == noted["copy_bundle"]["cover_headline"]
    assert service.get_previous_cover(pkg_id) == cover_a_bytes

    # Undo B -> A: restores light hero_triptych cover image, cover_palette, and cover_headline
    # while keeping dark inner slides, updated EN caption, TR caption, and review_note intact.
    undone_to_a = service.undo_cover(pkg_id, {"revision": changed_b["revision"]})
    assert slide_paths[0].read_bytes() == cover_a_bytes
    assert [p.read_bytes() for p in slide_paths[1:]] == inner_after_b
    assert undone_to_a["cover_template"] == "hero_triptych"
    assert undone_to_a["cover_palette"] == "light"
    assert undone_to_a["palette"] == "dark"
    assert undone_to_a["copy_bundle"]["cover_headline"] == noted["copy_bundle"]["cover_headline"]
    assert undone_to_a["theme_title"] == noted["theme_title"]
    assert undone_to_a["caption"] == changed_b["caption"]
    assert undone_to_a["caption_tr"] == "Türkçe metin sabit kalmalı."
    assert undone_to_a["review_note"] == noted["review_note"]

    # Change 2 (A -> C via cover_only): history remains bounded to 1 previous cover (A, overwriting B)
    changed_c = service.regenerate_package(
        pkg_id,
        {"mode": "cover_only", "cover_template": "full_bleed", "revision": undone_to_a["revision"]},
    )
    assert changed_c["cover_template"] == "full_bleed"
    assert changed_c["previous_cover"]["cover_template"] == "hero_triptych"
    assert service.get_previous_cover(pkg_id) == cover_a_bytes
    history_files = [p.name for p in pkg_dir.iterdir() if "previous_cover" in p.name]
    assert history_files == ["previous_cover.jpg"]


def test_legacy_draft_without_cover_history_opens_normally_and_rejects_undo(tmp_path: Path) -> None:
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    draft, = service.generate_drafts()
    pkg_id = draft["id"]
    manifest_path = service._manifest_path(pkg_id)
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw.pop("previous_cover", None)
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")

    loaded = service.get_package(pkg_id)
    assert "previous_cover" not in loaded
    assert any(p["id"] == pkg_id and "previous_cover" not in p for p in service.list_packages())
    with pytest.raises(StudioError) as get_exc:
        service.get_previous_cover(pkg_id)
    assert get_exc.value.status == 404
    with pytest.raises(StudioError) as undo_exc:
        service.undo_cover(pkg_id, {"revision": loaded["revision"]})
    assert undo_exc.value.status == 404


def test_stale_revision_blocks_cover_changes_and_undo_without_overwriting(tmp_path: Path) -> None:
    cover, *artworks = _make_sample_artworks(tmp_path / "src", count=5)
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "artworks": artworks,
            "cover_artwork": cover,
            "copy_bundle": _make_valid_bundle(),
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "slide_style": "artfolio_gallery",
        },
    )
    draft, = service.generate_drafts()
    pkg_id = draft["id"]
    rev1 = draft["revision"]

    rev2_pkg = service.regenerate_package(pkg_id, {"mode": "select_review_cover", "revision": rev1})
    rev3_pkg = service.update_style(
        pkg_id,
        {"cover_template": "warm_editorial", "revision": rev2_pkg["revision"]},
    )
    cover_path = service.get_slide_path(pkg_id, rev3_pkg["slides"][0])
    expected_cover = cover_path.read_bytes()
    expected_prev = service.get_previous_cover(pkg_id)

    for bad_payload in (
        {"revision": rev2_pkg["revision"]},
        {},
        {"revision": True},
    ):
        with pytest.raises(StudioError) as exc:
            service.undo_cover(pkg_id, bad_payload)
        assert exc.value.status == 409

    with pytest.raises(StudioError) as style_exc:
        service.update_style(pkg_id, {"cover_template": "classic_dark", "revision": rev2_pkg["revision"]})
    assert style_exc.value.status == 409

    with pytest.raises(StudioError) as regen_exc:
        service.regenerate_package(
            pkg_id,
            {"mode": "cover_only", "cover_template": "classic_dark", "revision": rev2_pkg["revision"]},
        )
    assert regen_exc.value.status == 409

    current = service.get_package(pkg_id)
    assert current["revision"] == rev3_pkg["revision"]
    assert current["cover_template"] == "warm_editorial"
    assert cover_path.read_bytes() == expected_cover
    assert service.get_previous_cover(pkg_id) == expected_prev


def test_failed_cover_change_and_failed_undo_preserve_active_cover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.carousel_studio_server as studio_mod

    cover, *artworks = _make_sample_artworks(tmp_path / "src", count=5)
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "artworks": artworks,
            "cover_artwork": cover,
            "copy_bundle": _make_valid_bundle(),
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "slide_style": "artfolio_gallery",
        },
    )
    draft, = service.generate_drafts()
    pkg_id = draft["id"]
    cover_path = service.get_slide_path(pkg_id, draft["slides"][0])
    initial_cover_bytes = cover_path.read_bytes()

    # 1. Failed render during cover change preserves active cover and creates no history
    def fail_render(*args, **kwargs):
        raise RuntimeError("simulated render failure")

    monkeypatch.setattr(studio_mod, "render_cover_slide", fail_render)
    with pytest.raises(RuntimeError, match="simulated render failure"):
        service.regenerate_package(pkg_id, {"mode": "select_review_cover", "revision": draft["revision"]})
    monkeypatch.undo()

    after_render_fail = service.get_package(pkg_id)
    assert after_render_fail["revision"] == draft["revision"]
    assert after_render_fail["cover_template"] == "classic_dark"
    assert "previous_cover" not in after_render_fail
    assert cover_path.read_bytes() == initial_cover_bytes

    # 2. Failed manifest commit during cover change rolls back slides and previous_cover.jpg
    real_write_json = studio_mod._atomic_write_json

    def fail_write_once(path: Path, data: dict) -> None:
        raise OSError("simulated disk full")

    monkeypatch.setattr(studio_mod, "_atomic_write_json", fail_write_once)
    with pytest.raises(OSError, match="simulated disk full"):
        service.regenerate_package(pkg_id, {"mode": "select_review_cover", "revision": draft["revision"]})
    monkeypatch.setattr(studio_mod, "_atomic_write_json", real_write_json)

    after_commit_fail = service.get_package(pkg_id)
    assert after_commit_fail["revision"] == draft["revision"]
    assert after_commit_fail["cover_template"] == "classic_dark"
    assert "previous_cover" not in after_commit_fail
    assert cover_path.read_bytes() == initial_cover_bytes
    assert not (service._package_dir(pkg_id) / "previous_cover.jpg").exists()

    # 3. Valid cover change succeeds, then failed manifest commit during undo rolls back cleanly
    switched = service.regenerate_package(pkg_id, {"mode": "select_review_cover", "revision": draft["revision"]})
    active_after_switch = cover_path.read_bytes()
    prev_after_switch = service.get_previous_cover(pkg_id)

    monkeypatch.setattr(studio_mod, "_atomic_write_json", fail_write_once)
    with pytest.raises(OSError, match="simulated disk full"):
        service.undo_cover(pkg_id, {"revision": switched["revision"]})
    monkeypatch.setattr(studio_mod, "_atomic_write_json", real_write_json)

    assert service.get_package(pkg_id)["revision"] == switched["revision"]
    assert service.get_package(pkg_id)["cover_template"] == "bold_accent"
    assert cover_path.read_bytes() == active_after_switch
    assert service.get_previous_cover(pkg_id) == prev_after_switch

    # 4. Corrupt previous_cover.jpg causes undo failure while preserving active cover
    prev_file = service._package_dir(pkg_id) / "previous_cover.jpg"
    prev_file.write_bytes(b"corrupt-not-a-jpeg")
    with pytest.raises(StudioError) as corrupt_exc:
        service.undo_cover(pkg_id, {"revision": switched["revision"]})
    assert corrupt_exc.value.status == 422
    assert service.get_package(pkg_id)["revision"] == switched["revision"]
    assert cover_path.read_bytes() == active_after_switch

    # 5. Missing previous_cover.jpg causes undo failure while preserving active cover
    prev_file.unlink()
    with pytest.raises(StudioError) as missing_exc:
        service.undo_cover(pkg_id, {"revision": switched["revision"]})
    assert missing_exc.value.status == 409
    assert service.get_package(pkg_id)["revision"] == switched["revision"]
    assert cover_path.read_bytes() == active_after_switch


def test_cover_history_http_endpoints_ui_and_approval_boundary(tmp_path: Path) -> None:
    approved_calls: list[dict] = []
    cover, *artworks = _make_sample_artworks(tmp_path / "src", count=5)
    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "artworks": artworks,
            "cover_artwork": cover,
            "copy_bundle": _make_valid_bundle(),
            "topic": _approvable_period_topic(),
            "caption_tr": "Türkçe HTTP testi.",
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "slide_style": "artfolio_gallery",
            "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT),
        },
        on_approve=lambda manifest, pkg_dir: approved_calls.append(
            {"slides": list(manifest["slides"]), "cover_template": manifest["cover_template"]}
        ),
    )
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        status, _, html_bytes = _request(port, "GET", "/")
        assert status == 200
        html = html_bytes.decode("utf-8")
        assert 'id="cover-history-card"' in html
        assert 'id="cover-history-compare"' in html
        assert 'id="btn-undo-cover"' in html
        assert "renderCoverHistory" in html
        assert "/undo-cover" in html

        token = _extract_csrf_token(html_bytes)
        origin = f"http://127.0.0.1:{port}"

        status, _, gen_data = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(gen_data)["generated"][0]
        pkg_id = pkg["id"]
        assert "previous_cover" not in pkg

        # GET /previous-cover is 404 before any cover change
        status, _, _ = _request(port, "GET", f"/api/packages/{pkg_id}/previous-cover")
        assert status == 404

        # Capture original cover image over HTTP
        status, _, orig_cover_bytes = _request(port, "GET", pkg["slide_urls"][0].split("?", 1)[0])
        assert status == 200

        # Switch review cover over HTTP
        status, _, switched_data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "select_review_cover", "revision": pkg["revision"]},
        )
        assert status == 200
        switched = json.loads(switched_data)
        assert switched["previous_cover"]["cover_template"] == "classic_dark"

        # GET /previous-cover returns original cover bytes with no-store header
        status, headers, prev_bytes = _request(port, "GET", f"/api/packages/{pkg_id}/previous-cover")
        assert status == 200
        assert headers["content-type"] == "image/jpeg"
        assert headers["cache-control"] == "no-store"
        assert prev_bytes == orig_cover_bytes

        # POST /undo-cover without CSRF token is rejected with 403
        status, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/undo-cover",
            origin=origin,
            token=None,
            body={"revision": switched["revision"]},
        )
        assert status == 403

        # POST /undo-cover with valid CSRF token and revision restores previous cover
        status, _, undone_data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/undo-cover",
            origin=origin,
            token=token,
            body={"revision": switched["revision"]},
        )
        assert status == 200
        undone = json.loads(undone_data)
        assert undone["cover_template"] == "classic_dark"
        assert undone["caption_tr"] == "Türkçe HTTP testi."
        status, _, restored_cover_bytes = _request(port, "GET", undone["slide_urls"][0].split("?", 1)[0])
        assert status == 200
        assert restored_cover_bytes == orig_cover_bytes

        # Approval flow remains unchanged; approved packages do not allow cover undo
        status, _, approved_data = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 200
        approved = json.loads(approved_data)
        assert approved["status"] == "approved"
        assert approved["sync_ready"] is True
        assert "previous_cover" not in approved
        assert len(approved_calls) == 1
        assert approved_calls[0]["cover_template"] == "classic_dark"
        assert "previous_cover.jpg" not in approved_calls[0]["slides"]

        status, _, _ = _request(port, "GET", f"/api/packages/{pkg_id}/previous-cover")
        assert status == 404
        status, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/undo-cover",
            origin=origin,
            token=token,
            body={"revision": approved["revision"]},
        )
        assert status == 409
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_story_similarity_empty_history_warning_and_non_blocking_approval(tmp_path: Path) -> None:
    """First draft handles empty history; similar new draft warns with concrete reasons and remains approvable."""
    artworks_a = _make_sample_artworks(tmp_path / "src_a", prefix="candle_a", count=4)
    for idx, art in enumerate(artworks_a):
        art["canonical_id"] = f"rijksmuseum_90{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = f"Gerrit van Honthorst {idx}"
        art["title"] = f"Quiet Room by Candlelight {idx}"

    artworks_b = _make_sample_artworks(tmp_path / "src_b", prefix="candle_b", count=4)
    for idx, art in enumerate(artworks_b):
        art["canonical_id"] = f"aic_10{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = f"Georges de La Tour {idx}"
        art["title"] = f"Solitude by a Single Candle {idx}"
        # The headline says "17th-Century"; the cover claim check (round 4) blocks 1880s dates.
        art["year"] = f"164{idx}"

    draft_specs = [
        {
            "theme_title": "Candlelight and Quiet Rooms in Baroque Painting",
            "artworks": artworks_a,
            "topic": {
                "topic_id": "quiet_candlelit_interiors",
                "title_en": "Candlelight and Quiet Rooms in Baroque Painting",
                "category": "mood_atmosphere",
                "format_type": "E",
                "description_en": "Baroque candlelit interiors using dark shadow for solitary intimacy.",
                "score_breakdown": _GOOD_SCORE_BREAKDOWN,
            },
            "copy_bundle": CarouselCopyBundle(
                cover_headline="Candlelight and Quiet Rooms in Baroque Painting",
                opening_hook="Baroque artists relied on candlelight and dark shadow to stage quiet domestic solitude.",
                narrative_paragraph=(
                    "Across quiet rooms, a single candle flame and deep shadow turn ordinary "
                    "domestic interiors into intimate scenes of solitude."
                ),
                closing_question="Which quiet room pulls you closest?",
                hashtags=["#BaroqueArt", "#Candlelight", "#Artfolio"],
                seo_keywords=["baroque candlelight", "quiet rooms"],
            ),
        },
        {
            "theme_title": "Why 17th-Century Painters Used a Single Candle to Stage Solitude",
            "artworks": artworks_b,
            "topic": {
                "topic_id": "baroque_candlelight_solitude",
                "title_en": "Why 17th-Century Painters Used a Single Candle to Stage Solitude",
                "category": "mood_atmosphere",
                "format_type": "visual_question",
                "description_en": "How candlelight and deep shadow shape quiet domestic solitude.",
                "score_breakdown": _GOOD_SCORE_BREAKDOWN,
            },
            "copy_bundle": CarouselCopyBundle(
                cover_headline="Why 17th-Century Painters Used a Single Candle to Stage Solitude",
                opening_hook="Painters used a single candle flame and deep shadow to stage quiet solitude.",
                narrative_paragraph=(
                    "In seventeenth-century domestic interiors, candlelight and dark shadow "
                    "create intimate scenes of quiet solitude."
                ),
                closing_question="Where does the light settle first?",
                hashtags=["#ArtHistory", "#Chiaroscuro", "#Artfolio"],
                seo_keywords=["single candle", "domestic solitude"],
            ),
        },
    ]
    calls = {"n": 0}

    def generator(use_gemini: bool = False, theme_title: str = "", exclude_ids: set[str] | None = None) -> dict:
        spec = draft_specs[calls["n"]]
        calls["n"] += 1
        return {**spec, "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT)}

    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)

    first = service.generate_drafts(count=1, use_gemini=False)[0]
    sim_first = first["story_similarity"]
    assert sim_first["advisory_only"] is True
    assert sim_first["blocked"] is False
    assert sim_first["compared_count"] == 0
    assert sim_first["has_warnings"] is False
    assert sim_first["warnings"] == []

    second = service.generate_drafts(count=1, use_gemini=False)[0]
    sim_second = second["story_similarity"]
    assert sim_second["advisory_only"] is True
    assert sim_second["blocked"] is False
    assert sim_second["compared_count"] == 1
    assert sim_second["has_warnings"] is True
    assert len(sim_second["warnings"]) == 1

    warning = sim_second["warnings"][0]
    assert warning["draft_id"] == first["id"]
    assert warning["title"] == "Candlelight and Quiet Rooms in Baroque Painting"
    assert warning["match_type"] == "same_claim_different_artworks"
    assert warning["shared_artwork_ids"] == []
    assert warning["reasons"]
    assert {"candlelight", "shadow", "solitude"}.issubset(set(warning["shared_concepts"]))

    # Advisory only: user can still approve the warned draft cleanly. The topic stays
    # on the manifest: the editorial gate must pass on its own merits (on-topic works).
    approved = service.approve_package(second["id"])
    assert approved["status"] == "approved"
    assert approved["sync_ready"] is True
    assert approved["story_similarity"]["has_warnings"] is True
    assert approved["story_similarity"]["blocked"] is False


def test_story_similarity_same_artist_and_artwork_alone_do_not_warn(tmp_path: Path) -> None:
    """Reusing the same artist and even the exact same artwork for a different story must not warn."""
    shared_artworks = _make_sample_artworks(tmp_path / "vermeer", prefix="vermeer", count=4)
    for idx, art in enumerate(shared_artworks):
        art["canonical_id"] = f"rijksmuseum_sk_a_234{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = "Johannes Vermeer"

    draft_specs = [
        {
            "theme_title": "The Delft Textile Trade Hidden in One Blue Apron",
            "artworks": [dict(a) for a in shared_artworks],
            "copy_bundle": CarouselCopyBundle(
                cover_headline="The Delft Textile Trade Hidden in One Blue Apron",
                opening_hook="Imported indigo dye and guild wool markets shaped seventeenth-century Delft.",
                narrative_paragraph=(
                    "Imported indigo dye and guild wool commerce explain why a working maid's "
                    "blue apron carried real economic weight in Delft workshops."
                ),
                closing_question="What trade detail stands out most?",
                hashtags=["#Delft", "#Textiles", "#Artfolio"],
                seo_keywords=["delft textile trade", "indigo dye"],
            ),
        },
        {
            "theme_title": "How Vermeer Built Optical Depth With Camera Obscura Blur",
            "artworks": [dict(a) for a in shared_artworks],
            "copy_bundle": CarouselCopyBundle(
                cover_headline="How Vermeer Built Optical Depth With Camera Obscura Blur",
                opening_hook="Lens-like specular highlights and foreground optical blur guide the eye.",
                narrative_paragraph=(
                    "Out-of-focus specular highlights and soft lens circles construct optical depth "
                    "across the foreground bread basket and ceramic pitcher."
                ),
                closing_question="Can you spot the soft lens circles?",
                hashtags=["#Optics", "#PaintingTechnique", "#Artfolio"],
                seo_keywords=["camera obscura", "optical blur"],
            ),
        },
    ]
    calls = {"n": 0}

    def generator(use_gemini: bool = False, theme_title: str = "", exclude_ids: set[str] | None = None) -> dict:
        spec = draft_specs[calls["n"]]
        calls["n"] += 1
        return {**spec, "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT)}

    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    service.generate_drafts(count=1, use_gemini=False)
    second = service.generate_drafts(count=1, use_gemini=False)[0]

    sim = second["story_similarity"]
    assert sim["advisory_only"] is True
    assert sim["blocked"] is False
    assert sim["has_warnings"] is False
    assert sim["warnings"] == []
    assert len(sim["most_similar"]) == 1
    suppressed = set(sim["most_similar"][0]["suppressed_reasons"])
    assert "shared_artwork_alone_not_a_warning" in suppressed
    assert "shared_artist_alone_not_a_warning" in suppressed


def test_story_similarity_handles_legacy_packages_and_ignores_rejected(tmp_path: Path) -> None:
    """Legacy manifests without story_similarity/topic/copy_bundle work safely; rejected drafts are ignored."""
    studio_dir = tmp_path / "studio"
    packages_dir = studio_dir / "packages"

    # Legacy manifest (no story_similarity, no topic, no copy_bundle, caption-only, legacy artic_ id, None fields)
    legacy_dir = packages_dir / "pkg-legacy01"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_manifest = {
        "id": "pkg-legacy01",
        "status": "approved",
        "theme_title": "Private Letters by the Window",
        "caption": (
            "Dutch interior painters used folded letters and quiet window light to imply "
            "unseen correspondence and private emotion.\n\n"
            "1. Gerard ter Borch, Woman Reading a Letter (1662) - Rijksmuseum\n"
            "#artfolio #dutchpainting"
        ),
        "artworks": [{"id": "artic_9999", "artist": "Gerard ter Borch"}],
        "slides": [],
        "topic": None,
        "copy_bundle": None,
        "created_at": "2025-04-01T10:00:00+00:00",
    }
    (legacy_dir / "manifest.json").write_text(json.dumps(legacy_manifest), encoding="utf-8")

    # Rejected manifest with an identical story — must NOT produce a warning for new drafts
    rejected_dir = packages_dir / "pkg-reject01"
    rejected_dir.mkdir(parents=True, exist_ok=True)
    rejected_manifest = {
        "id": "pkg-reject01",
        "status": "rejected",
        "theme_title": "Discarded Letter Draft",
        "caption": (
            "Dutch interior painters used folded letters and quiet window light to imply "
            "unseen correspondence and private emotion."
        ),
        "artworks": [{"id": "met_5555", "artist": "Pieter de Hooch"}],
        "slides": [],
        "created_at": "2025-05-01T10:00:00+00:00",
    }
    (rejected_dir / "manifest.json").write_text(json.dumps(rejected_manifest), encoding="utf-8")

    artworks_new = _make_sample_artworks(tmp_path / "src_new", prefix="letters", count=4)
    for idx, art in enumerate(artworks_new):
        art["canonical_id"] = f"met_770{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = f"Gabriel Metsu {idx}"

    def generator(use_gemini: bool = False, theme_title: str = "", exclude_ids: set[str] | None = None) -> dict:
        return {
            "theme_title": "Letters Held in Quiet Rooms",
            "artworks": artworks_new,
            "copy_bundle": CarouselCopyBundle(
                cover_headline="Letters Held in Quiet Rooms",
                opening_hook="A folded letter turns a quiet domestic room into suspended drama.",
                narrative_paragraph=(
                    "Dutch interior painters used folded letters and soft window light "
                    "to suggest unseen correspondence and private emotion."
                ),
                closing_question="Which letter feels most urgent?",
                hashtags=["#DutchInterior", "#LettersInArt", "#Artfolio"],
                seo_keywords=["folded letters", "window light"],
            ),
        }

    service = CarouselStudioService(studio_dir, draft_generator=generator)

    # Reading the legacy package directly must work cleanly
    loaded_legacy = service.get_package("pkg-legacy01")
    assert loaded_legacy["id"] == "pkg-legacy01"
    assert loaded_legacy["story_similarity"]["advisory_only"] is True
    assert loaded_legacy["story_similarity"]["blocked"] is False

    # Generating a new draft compares against the legacy approved package, ignoring the rejected one
    created = service.generate_drafts(count=1, use_gemini=False)[0]
    sim = created["story_similarity"]
    assert sim["compared_count"] == 1
    assert sim["has_warnings"] is True
    assert [w["draft_id"] for w in sim["warnings"]] == ["pkg-legacy01"]
    assert sim["warnings"][0]["title"] == "Private Letters by the Window"
    assert sim["warnings"][0]["reasons"]


def test_story_similarity_http_server_and_ui_integration(tmp_path: Path) -> None:
    """Real Studio HTTP server serves similarity UI and exposes non-blocking warnings over API."""
    artworks_1 = _make_sample_artworks(tmp_path / "http_a", prefix="storm_a", count=4)
    artworks_2 = _make_sample_artworks(tmp_path / "http_b", prefix="storm_b", count=4)
    for idx, art in enumerate(artworks_1):
        art["canonical_id"] = f"met_810{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = f"Willem van de Velde {idx}"
        art["title"] = f"Shipwreck in a Storm {idx}"
    for idx, art in enumerate(artworks_2):
        art["canonical_id"] = f"aic_820{idx}"
        art["id"] = art["canonical_id"]
        art["artist"] = f"Ivan Aivazovsky {idx}"
        art["title"] = f"Storm Waves and a Shipwreck {idx}"

    specs = [
        {
            "theme_title": "Shipwrecks and Storm Waves in Maritime Painting",
            "topic": {
                "topic_id": "maritime_shipwreck_storm",
                "title_en": "Shipwrecks and Storm Waves in Maritime Painting",
                "category": "mood_atmosphere",
                "format_type": "E",
                "description_en": "Storm waves and shipwrecks in maritime painting.",
                "score_breakdown": _GOOD_SCORE_BREAKDOWN,
            },
            "artworks": artworks_1,
            "copy_bundle": CarouselCopyBundle(
                cover_headline="Shipwrecks and Storm Waves in Maritime Painting",
                opening_hook="Storm waves and tilted shipwrecks dramatize maritime danger at sea.",
                narrative_paragraph=(
                    "Marine painters used towering storm waves, torn sails, and dark sea foam "
                    "to stage shipwrecks and human vulnerability on the open ocean."
                ),
                closing_question="Which storm feels most overwhelming?",
                hashtags=["#MaritimeArt", "#StormAtSea", "#Artfolio"],
                seo_keywords=["maritime storm", "shipwreck painting"],
            ),
        },
        {
            "theme_title": "How Marine Painters Turned Storm Waves Into Shipwreck Drama",
            "topic": {
                "topic_id": "marine_storm_shipwreck_drama",
                "title_en": "How Marine Painters Turned Storm Waves Into Shipwreck Drama",
                "category": "mood_atmosphere",
                "format_type": "E",
                "description_en": "Storm waves and shipwrecks in maritime painting.",
                "score_breakdown": _GOOD_SCORE_BREAKDOWN,
            },
            "artworks": artworks_2,
            "copy_bundle": CarouselCopyBundle(
                cover_headline="How Marine Painters Turned Storm Waves Into Shipwreck Drama",
                opening_hook="Towering storm waves and torn sails turn open ocean scenes into shipwreck drama.",
                narrative_paragraph=(
                    "Across maritime canvases, towering storm waves, torn sails, and dark sea foam "
                    "dramatize shipwrecks and human vulnerability on the open ocean."
                ),
                closing_question="Which wave pulls your gaze first?",
                hashtags=["#Seascape", "#ArtHistory", "#Artfolio"],
                seo_keywords=["storm waves", "shipwreck drama"],
            ),
        },
    ]
    idx_state = {"i": 0}

    def generator(use_gemini: bool = False, theme_title: str = "", exclude_ids: set[str] | None = None) -> dict:
        spec = specs[idx_state["i"]]
        idx_state["i"] += 1
        return {**spec, "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT)}

    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_address[1]
    try:
        status, _, html_bytes = _request(port, "GET", "/")
        assert status == 200
        html = html_bytes.decode("utf-8")
        assert 'id="story-similarity-card"' in html
        assert 'id="story-similarity-list"' in html
        assert 'id="similarity-badge"' in html
        assert "renderStorySimilarity" in html
        assert "onay engellenmez" in html.lower()

        token = _extract_csrf_token(html_bytes)
        origin = f"http://127.0.0.1:{port}"

        st1, _, data1 = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert st1 == 201
        pkg1 = json.loads(data1)["generated"][0]
        assert pkg1["story_similarity"]["has_warnings"] is False

        st2, _, data2 = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert st2 == 201
        pkg2 = json.loads(data2)["generated"][0]
        sim = pkg2["story_similarity"]
        assert sim["has_warnings"] is True
        assert sim["advisory_only"] is True
        assert sim["blocked"] is False
        assert sim["warnings"][0]["title"] == "Shipwrecks and Storm Waves in Maritime Painting"
        assert sim["warnings"][0]["reasons"]

        # GET /api/status returns the warning payload for the review UI
        st_status, _, status_bytes = _request(port, "GET", "/api/status")
        assert st_status == 200
        status_payload = json.loads(status_bytes)
        by_id = {p["id"]: p for p in status_payload["packages"]}
        assert by_id[pkg2["id"]]["story_similarity"]["has_warnings"] is True
        assert by_id[pkg2["id"]]["story_similarity"]["warnings"][0]["title"] == pkg1["theme_title"]

        # POST /api/packages/<id>/approve still succeeds (user decides)
        st_app, _, app_bytes = _request(
            port, "POST", f"/api/packages/{pkg2['id']}/approve", origin=origin, token=token, body={}
        )
        assert st_app == 200
        approved = json.loads(app_bytes)
        assert approved["status"] == "approved"
        assert approved["sync_ready"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_preference_suggestions_zero_notes_and_repeated_revisions(tmp_path: Path) -> None:
    """Zero notes and repeated revisions of a single draft never produce preference suggestions."""
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)

    # Scenario 1: zero notes across local test drafts
    draft_a, draft_b = service.generate_drafts(count=2, use_gemini=False)
    zero_report = service.get_preference_suggestions()
    assert zero_report["status"] == "insufficient_data"
    assert zero_report["insufficient_data"] is True
    assert zero_report["scanned_manifest_count"] == 2
    assert zero_report["annotated_draft_count"] == 0
    assert zero_report["suggestions"] == []

    status_zero = service.get_status()
    assert status_zero["preference_suggestions"] == zero_report

    # Scenario 2: repeated revisions of the SAME draft must not count as multiple drafts
    rev2 = service.update_review_note(
        draft_a["id"],
        {
            "scope": "cover",
            "note": "Başlık bir ayrıntıdan söz ediyor ama ayrıntı görselde seçilmiyor.",
            "revision": draft_a["revision"],
        },
    )
    rev3 = service.update_style(
        draft_a["id"],
        {"palette": "dark", "revision": rev2["revision"]},
    )
    rev4 = service.update_review_note(
        draft_a["id"],
        {
            "scope": "cover",
            "note": "Kapak başlığındaki detay görselde net görünmüyor.",
            "revision": rev3["revision"],
        },
    )
    assert rev4["revision"] == draft_a["revision"] + 3

    repeated_report = service.get_preference_suggestions()
    assert repeated_report["status"] == "insufficient_data"
    assert repeated_report["insufficient_data"] is True
    assert repeated_report["scanned_manifest_count"] == 2
    assert repeated_report["annotated_draft_count"] == 1
    assert repeated_report["one_off_note_count"] == 1
    assert repeated_report["suggestions"] == []
    assert draft_b["id"] != draft_a["id"]


def test_preference_suggestions_two_independent_drafts_http_ui_and_advisory_only(
    tmp_path: Path,
) -> None:
    """Two independent drafts with recurring review notes surface advisory suggestions over HTTP/UI."""
    generator, _ = _make_stub_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=generator)
    server, thread = _start_test_server(service)
    port = server.server_address[1]
    try:
        st_html, _, html_bytes = _request(port, "GET", "/")
        assert st_html == 200
        html = html_bytes.decode("utf-8")
        assert 'id="preference-suggestions-card" hidden' in html
        assert 'id="preference-suggestions-list"' in html
        assert "renderPreferenceSuggestions" in html
        assert "otomatik değiştirmez" in html.lower()

        token = _extract_csrf_token(html_bytes)
        origin = f"http://127.0.0.1:{port}"

        # Create two independent local test drafts
        st_gen, _, gen_bytes = _request(
            port,
            "POST",
            "/api/generate",
            origin=origin,
            token=token,
            body={"count": 2, "use_gemini": False},
        )
        assert st_gen == 201
        pkg1, pkg2 = json.loads(gen_bytes)["generated"]
        assert pkg1["id"] != pkg2["id"]

        # Zero-note check via HTTP endpoints
        st_pref0, _, pref0_bytes = _request(port, "GET", "/api/preference-suggestions")
        assert st_pref0 == 200
        pref0 = json.loads(pref0_bytes)
        assert pref0["status"] == "insufficient_data"
        assert pref0["insufficient_data"] is True
        assert pref0["suggestions"] == []

        # Save recurring review note on draft 1 (and re-save once to verify revision dedup)
        st_n1a, _, n1a_bytes = _request(
            port,
            "POST",
            f"/api/packages/{pkg1['id']}/review-note",
            origin=origin,
            token=token,
            body={
                "scope": "cover",
                "note": "Başlık bir ayrıntıdan söz ediyor ama ayrıntı görselde seçilmiyor.",
                "revision": pkg1["revision"],
            },
        )
        assert st_n1a == 200
        pkg1_v2 = json.loads(n1a_bytes)

        st_n1b, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg1['id']}/review-note",
            origin=origin,
            token=token,
            body={
                "scope": "cover",
                "note": "Başlık bir ayrıntıdan söz ediyor ama ayrıntı görselde net seçilmiyor.",
                "revision": pkg1_v2["revision"],
            },
        )
        assert st_n1b == 200

        st_pref1, _, pref1_bytes = _request(port, "GET", "/api/preference-suggestions")
        assert st_pref1 == 200
        pref1 = json.loads(pref1_bytes)
        assert pref1["insufficient_data"] is True
        assert pref1["annotated_draft_count"] == 1
        assert pref1["suggestions"] == []

        # Save matching review note on independent draft 2
        st_n2, _, n2_bytes = _request(
            port,
            "POST",
            f"/api/packages/{pkg2['id']}/review-note",
            origin=origin,
            token=token,
            body={
                "scope": "cover",
                "note": "Kapak başlığındaki detay görselde görünmüyor.",
                "revision": pkg2["revision"],
            },
        )
        assert st_n2 == 200
        pkg2_v2 = json.loads(n2_bytes)

        # Both /api/status and /api/preference-suggestions expose the suggestion & supporting drafts
        st_status, _, status_bytes = _request(port, "GET", "/api/status")
        assert st_status == 200
        status_payload = json.loads(status_bytes)
        report = status_payload["preference_suggestions"]

        st_pref2, _, pref2_bytes = _request(port, "GET", "/api/preference-suggestions")
        assert st_pref2 == 200
        assert json.loads(pref2_bytes) == report

        assert report["status"] == "ready"
        assert report["insufficient_data"] is False
        assert report["annotated_draft_count"] == 2
        assert len(report["suggestions"]) == 1

        suggestion = report["suggestions"][0]
        assert suggestion["suggestion_id"] == "cover:headline_detail_not_visible"
        assert suggestion["scope"] == "cover"
        assert suggestion["example_count"] == 2
        assert suggestion["draft_ids"] == sorted([pkg1["id"], pkg2["id"]])
        assert "ayrıntının" in suggestion["suggestion"]
        assert "—" not in suggestion["suggestion"]
        supporting_ids = [item["draft_id"] for item in suggestion["supporting_drafts"]]
        assert supporting_ids == sorted([pkg1["id"], pkg2["id"]])
        for evidence in suggestion["supporting_drafts"]:
            assert evidence["theme_title"]
            assert evidence["note_excerpt"]

        # Advisory-only: defaults, design, and approval flow are not mutated or blocked
        assert pkg2_v2["cover_template"] == pkg2["cover_template"]
        assert pkg2_v2["palette"] == pkg2["palette"]
        assert pkg2_v2["caption"] == pkg2["caption"]
        st_app, _, app_bytes = _request(
            port,
            "POST",
            f"/api/packages/{pkg1['id']}/approve",
            origin=origin,
            token=token,
            body={},
        )
        assert st_app == 200
        assert json.loads(app_bytes)["status"] == "approved"

        # Clearing draft 2's review note drops back to insufficient_data (no stale card)
        st_clr, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg2['id']}/review-note",
            origin=origin,
            token=token,
            body={"scope": None, "revision": pkg2_v2["revision"]},
        )
        assert st_clr == 200
        st_pref3, _, pref3_bytes = _request(port, "GET", "/api/preference-suggestions")
        assert st_pref3 == 200
        pref3 = json.loads(pref3_bytes)
        assert pref3["status"] == "insufficient_data"
        assert pref3["insufficient_data"] is True
        assert pref3["suggestions"] == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_generate_passes_pinned_ids_and_rejects_non_list(tmp_path: Path) -> None:
    seen: list[dict] = []

    def fake_generator(**kwargs):
        seen.append(kwargs)
        raise StudioError(422, "stop after capture")

    service = CarouselStudioService(tmp_path / "studio", draft_generator=fake_generator)
    server, thread = _start_test_server(service)
    port = server.server_port
    try:
        _, _, body = _request(port, "GET", "/")
        token = _extract_csrf_token(body)
        origin = f"http://127.0.0.1:{port}"
        ids = ["a1", "b2", "c3", "d4", "e5"]
        status, _, _ = _request(port, "POST", "/api/generate", origin=origin, token=token,
                                body={"count": 1, "use_gemini": False, "topic_id": "t1", "pinned_ids": ids})
        assert status == 422
        assert seen[-1]["pinned_ids"] == ids
        status, _, raw = _request(port, "POST", "/api/generate", origin=origin, token=token,
                                  body={"count": 1, "topic_id": "t1", "pinned_ids": "a1,b2"})
        assert status == 400
        assert "pinned_ids" in raw.decode()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
