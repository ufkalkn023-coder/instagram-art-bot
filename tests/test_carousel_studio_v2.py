"""Tests for Carousel Studio V2 endpoints, granular regeneration, editorial gate, and grid preview."""

from __future__ import annotations

import copy
import io
import json
import threading
from pathlib import Path

from PIL import Image

from src.carousel_copy import build_curatorial_caption_bundle
from src.carousel_studio_server import CarouselStudioService, create_studio_server
from src.curatorial_topics import V2_COVER_FAMILIES, V2_PALETTES
from tests._helpers import MODEL_COPY_AUDIT
from tests.test_carousel_studio_server import (
    _extract_csrf_token,
    _make_source_image,
    _request,
)


def _start_server(service: CarouselStudioService):
    server = create_studio_server(service, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _make_v2_topic(
    *,
    topic_id: str = "nocturnes_1888",
    title_en: str = "Nocturnes Painted in 1888",
    title_tr: str = "1888 Yilinda Resmedilen Nokturler",
    exact_year: int | None = 1888,
    score_override: dict[str, int] | None = None,
) -> dict:
    breakdown = score_override or {
        "curiosity": 14,
        "thematic_link": 18,
        "visual_appeal": 14,
        "originality": 9,
        "save_potential": 9,
        "share_potential": 8,
        "source_reliability": 14,
        "completeness": 5,
    }
    criteria: dict = {"search_queries": ["night", "1888"], "min_works": 3, "target_works": 4}
    if exact_year is not None:
        criteria["exact_year"] = exact_year
    return {
        "topic_id": topic_id,
        "title_en": title_en,
        "title_tr": title_tr,
        "category": "specific_year",
        "format_type": "C",
        "description_en": "Four verified museum paintings dated to 1888 showing evening light.",
        "description_tr": "1888 yilina tarihlenen dort dogrulanmis muze resmi.",
        "selection_criteria": criteria,
        "potential_sources": ["met", "aic"],
        "cover_family": "timeline_cover",
        "palette": "midnight_blue",
        "estimated_slides": 5,
        "score_breakdown": breakdown,
        "editorial_score": sum(breakdown.values()),
        "verification_status": "verified_ready",
    }


def _make_v2_artworks(root: Path, *, prefix: str = "v2", count: int = 4, year: str = "1888") -> list[dict]:
    colors = [
        (36, 52, 84),
        (82, 54, 48),
        (54, 88, 72),
        (124, 96, 54),
        (72, 64, 108),
    ]
    rows: list[dict] = []
    for idx in range(1, count + 1):
        img_path = _make_source_image(
            root / f"{prefix}_{idx}.jpg",
            colors[(idx - 1) % len(colors)],
            size=(1000, 1250),
        )
        rows.append(
            {
                "id": f"met_{prefix}_{idx}",
                "canonical_id": f"met_{prefix}_{idx}",
                "source": "met",
                "title": f"Evening Harbor {idx}",
                "artist": f"Painter {idx}",
                "year": year,
                "date": year,
                "medium": "Oil on canvas",
                "museum": "The Metropolitan Museum of Art",
                "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
                "is_public_domain": True,
                "source_url": f"https://www.metmuseum.org/art/collection/search/{1000 + idx}",
                "inclusion_reason_en": f"Dated precisely to {year} with verified evening light motif.",
                "inclusion_reason_tr": f"Kesin olarak {year} yilina tarihlenen aksam isigi eseri.",
                "image_path": str(img_path),
                "image_width": 1000,
                "image_height": 1250,
            }
        )
    return rows


def _make_v2_generator(root: Path, *, topic: dict | None = None):
    calls: list[dict] = []

    def _gen(
        *,
        use_gemini: bool = False,
        theme_title: str = "",
        topic_id: str | None = None,
        exclude_ids: set[str] | None = None,
    ) -> dict:
        idx = len(calls) + 1
        calls.append(
            {
                "use_gemini": use_gemini,
                "theme_title": theme_title,
                "topic_id": topic_id,
                "exclude_ids": set(exclude_ids or ()),
            }
        )
        active_topic = dict(topic) if topic is not None else _make_v2_topic(topic_id=topic_id or f"topic_{idx}")
        if theme_title:
            active_topic["title_en"] = theme_title
        artworks = _make_v2_artworks(root / f"batch_{idx}", prefix=f"b{idx}", count=4)
        copy_res = build_curatorial_caption_bundle(active_topic, artworks, allow_gemini=use_gemini)
        return {
            "theme_title": copy_res.title_en,
            "title_tr": copy_res.title_tr,
            "topic": active_topic,
            "artworks": artworks,
            "copy_bundle": copy_res.bundle,
            "caption": copy_res.caption_en,
            "caption_tr": copy_res.caption_tr,
            "cover_template": active_topic.get("cover_family", "timeline_cover"),
            "palette": active_topic.get("palette", "midnight_blue"),
            # Regeneration-mechanics stub: stands for model-written copy (publish gate).
            "selection_audit": copy.deepcopy(MODEL_COPY_AUDIT),
        }

    return _gen, calls


def test_topics_endpoint_and_generate_with_topic_id(tmp_path: Path) -> None:
    gen, calls = _make_v2_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    server, thread = _start_server(service)
    port = server.server_port
    try:
        status, _, html = _request(port, "GET", "/")
        assert status == 200
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        # GET /api/topics returns scored topics with required V2 fields
        status, _, body = _request(port, "GET", "/api/topics?limit=10")
        assert status == 200
        payload = json.loads(body)
        assert payload["count"] == len(payload["topics"])
        assert 1 <= payload["count"] <= 10
        first = payload["topics"][0]
        for key in (
            "topic_id",
            "title_en",
            "title_tr",
            "category",
            "description_en",
            "description_tr",
            "editorial_score",
            "verification_status",
            "cover_family",
            "palette",
            "estimated_slides",
            "potential_sources",
        ):
            assert key in first

        # Category filter works
        cat = first["category"]
        status, _, cat_body = _request(port, "GET", f"/api/topics?category={cat}&limit=5")
        assert status == 200
        cat_topics = json.loads(cat_body)["topics"]
        assert cat_topics and all(t["category"] == cat for t in cat_topics)

        # POST /api/generate forwards topic_id to draft_generator
        status, _, gen_body = _request(
            port,
            "POST",
            "/api/generate",
            origin=origin,
            token=token,
            body={"count": 1, "topic_id": first["topic_id"], "use_gemini": False},
        )
        assert status == 201
        assert calls[-1]["topic_id"] == first["topic_id"]
        pkg = json.loads(gen_body)["generated"][0]
        assert pkg["artworks"][0]["inclusion_reason_tr"]
        assert pkg["artworks"][0]["source_url"].startswith("https://")
        assert pkg["artworks"][0]["rights_status"] == "CONFIRMED_PUBLIC_DOMAIN"
        assert pkg["editorial_quality"]["passed"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_granular_regeneration_modes(tmp_path: Path) -> None:
    gen, calls = _make_v2_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    server, thread = _start_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, body = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(body)["generated"][0]
        pkg_id = pkg["id"]
        slides_dir = service.package_slides_dir(pkg_id)

        # Approve first so we can verify regeneration demotes approved -> draft
        status, _, _ = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 200

        inner_before = (slides_dir / "slide_02.jpg").read_bytes()
        cover_before = (slides_dir / "slide_01_cover.jpg").read_bytes()

        # 1. cover_only: re-renders only cover, leaves inner slides intact, demotes to draft
        status, _, body = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "cover_only", "cover_template": "full_bleed"},
        )
        assert status == 200
        updated = json.loads(body)
        assert updated["cover_template"] == "full_bleed"
        assert updated["status"] == "draft"
        assert (slides_dir / "slide_02.jpg").read_bytes() == inner_before
        assert (slides_dir / "slide_01_cover.jpg").read_bytes() != cover_before

        # 2. caption_only: rewrites EN + TR caption without touching slides or calling generator
        cover_after = (slides_dir / "slide_01_cover.jpg").read_bytes()
        status, _, body = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "caption_only", "use_gemini": False},
        )
        assert status == 200
        cap_updated = json.loads(body)
        assert cap_updated["caption"]
        assert cap_updated["caption_tr"]
        assert (slides_dir / "slide_01_cover.jpg").read_bytes() == cover_after
        assert len(calls) == 1  # ZERO research re-run

        # 3. single_slide: re-renders only slide_index=1 with detail_callout
        slide3_before = (slides_dir / "slide_03.jpg").read_bytes()
        status, _, body = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "single_slide", "slide_index": 1, "slide_style": "detail_callout"},
        )
        assert status == 200
        assert (slides_dir / "slide_01_cover.jpg").read_bytes() == cover_after
        assert (slides_dir / "slide_03.jpg").read_bytes() == slide3_before
        assert (slides_dir / "slide_02.jpg").read_bytes() != inner_before

        # Invalid slide_index=0 is rejected
        status, _, _ = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "single_slide", "slide_index": 0},
        )
        assert status == 400

        # 4. alt_covers: creates 3 distinct alt_cover_*.jpg previews and serves them
        status, _, body = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/regenerate",
            origin=origin,
            token=token,
            body={"mode": "alt_covers"},
        )
        assert status == 200
        alt_payload = json.loads(body)
        alts = alt_payload["alternatives"]
        assert len(alts) == 3
        assert len({a["cover_template"] for a in alts}) == 3
        for idx, alt in enumerate(alts, start=1):
            assert alt["filename"] == f"alt_cover_{idx}.jpg"
            assert (slides_dir / alt["filename"]).is_file()
            img_status, img_headers, img_bytes = _request(port, "GET", alt["url"])
            assert img_status == 200
            assert img_headers["content-type"] == "image/jpeg"
            with Image.open(io.BytesIO(img_bytes)) as im:
                assert im.size == (1080, 1350)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_single_artwork_replace_and_demotion(tmp_path: Path) -> None:
    gen, _ = _make_v2_generator(tmp_path / "src")
    replacement_art = _make_v2_artworks(tmp_path / "repl", prefix="swap", count=1)[0]
    replacement_art["title"] = "Moonlit Pier Replacement"
    replacement_art["artist"] = "Replacement Master"

    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=gen,
        replacement_provider=lambda **_: dict(replacement_art),
    )
    server, thread = _start_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, body = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(body)["generated"][0]
        pkg_id = pkg["id"]
        old_id = pkg["artworks"][1]["id"]

        # Approve first
        status, _, _ = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 200

        # Replace artwork[1]
        status, _, body = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/slides",
            origin=origin,
            token=token,
            body={"action": "replace", "artwork_id": old_id},
        )
        assert status == 200
        swapped = json.loads(body)
        assert swapped["status"] == "draft"
        assert swapped["sync_ready"] is False
        assert swapped["artworks"][1]["id"] == replacement_art["id"]
        assert "Moonlit Pier Replacement" in swapped["caption"]
        assert "Replacement Master" in swapped["caption"]
        assert swapped["preflight"]["passed"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_editorial_quality_gate_blocks_approval_even_when_preflight_passes(tmp_path: Path) -> None:
    # Generic catalogue title triggers editorial quality gate failure even though slides & preflight pass
    generic_topic = _make_v2_topic(
        topic_id="bad_generic",
        title_en="Quiet Works from Museum Collections",
        title_tr="Muze Koleksiyonlarindan Sessiz Eserler",
    )
    gen, _ = _make_v2_generator(tmp_path / "src", topic=generic_topic)
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    server, thread = _start_server(service)
    port = server.server_port
    try:
        _, _, html = _request(port, "GET", "/")
        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, body = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(body)["generated"][0]
        pkg_id = pkg["id"]
        assert pkg["preflight"]["passed"] is True
        assert pkg["editorial_quality"]["passed"] is False

        status, _, err_body = _request(
            port, "POST", f"/api/packages/{pkg_id}/approve", origin=origin, token=token, body={}
        )
        assert status == 422
        err_payload = json.loads(err_body)
        assert err_payload["preflight"]["passed"] is True
        assert err_payload["editorial_quality"]["passed"] is False
        assert err_payload["violations"]
        assert service.get_package(pkg_id)["status"] == "draft"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_all_10_v2_cover_families_9_palettes_slide_styles_headline_caption_and_grid(tmp_path: Path) -> None:
    gen, calls = _make_v2_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    server, thread = _start_server(service)
    port = server.server_port
    try:
        status, _, html = _request(port, "GET", "/")
        assert status == 200
        html_str = html.decode("utf-8")
        for marker in (
            "Konu Keşfi",
            "Grid Önizleme",
            "Alternatif Kapaklar",
            "Sadece Kapağı Yenile",
            "Sadece Caption'ı Yenile",
            "Teknik Kontrol",
            "Editoryal:",
            "tab-cap-en",
            "tab-cap-tr",
        ):
            assert marker in html_str

        token = _extract_csrf_token(html)
        origin = f"http://127.0.0.1:{port}"

        status, _, body = _request(
            port, "POST", "/api/generate", origin=origin, token=token, body={"count": 1, "use_gemini": False}
        )
        assert status == 201
        pkg = json.loads(body)["generated"][0]
        pkg_id = pkg["id"]

        # Verify all 10 V2 cover families work via /style without re-running research
        for fam in V2_COVER_FAMILIES:
            status, _, data = _request(
                port,
                "POST",
                f"/api/packages/{pkg_id}/style",
                origin=origin,
                token=token,
                body={"cover_template": fam},
            )
            assert status == 200, f"Failed for cover family {fam}"
            assert json.loads(data)["cover_template"] == fam

        # Verify all 9 V2 palettes work via /style
        for pal in V2_PALETTES:
            status, _, data = _request(
                port,
                "POST",
                f"/api/packages/{pkg_id}/style",
                origin=origin,
                token=token,
                body={"palette": pal},
            )
            assert status == 200, f"Failed for palette {pal}"
            assert json.loads(data)["palette"] == pal

        # Verify slide_style + cover_headline + caption edit in /style
        custom_caption = pkg["caption"].replace("Evening Harbor 1", "Evening Harbor 1")
        status, _, data = _request(
            port,
            "POST",
            f"/api/packages/{pkg_id}/style",
            origin=origin,
            token=token,
            body={
                "slide_style": "editorial_context",
                "cover_headline": "Evening Light in 1888",
                "caption": custom_caption,
            },
        )
        assert status == 200
        styled = json.loads(data)
        assert styled["slide_style"] == "editorial_context"
        assert styled["theme_title"] == "Evening Light in 1888"
        assert styled["caption"] == custom_caption
        assert len(calls) == 1  # Zero research re-runs

        # GET /api/grid serves a valid 3x3 JPEG preview
        status, headers, grid_bytes = _request(port, "GET", "/api/grid")
        assert status == 200
        assert headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(grid_bytes)) as grid_img:
            assert grid_img.format == "JPEG"
            assert grid_img.size[0] >= 1000 and grid_img.size[1] >= 1000
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_list_packages_cache_refreshes_when_a_manifest_changes(tmp_path: Path) -> None:
    gen, _ = _make_v2_generator(tmp_path / "src")
    service = CarouselStudioService(tmp_path / "studio", draft_generator=gen)
    service.generate_drafts(count=2)

    first = service.list_packages()
    assert len(first) == 2
    first[0]["theme_title"] = "mutated by caller"
    assert service.list_packages()[0]["theme_title"] != "mutated by caller"

    target = first[1]["id"]
    manifest_path = tmp_path / "studio" / "packages" / target / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["theme_title"] = "Edited on disk by another process"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    refreshed = {item["id"]: item for item in service.list_packages()}
    assert refreshed[target]["theme_title"] == "Edited on disk by another process"
