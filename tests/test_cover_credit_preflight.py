"""Focused tests for structured cover credit parsing and ai_slop preflight scoping."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.carousel_caption import format_cover_credit, format_ordered_museum_credits
from src.carousel_preflight import run_carousel_preflight
from src.editorial_quality_gate import evaluate_editorial_quality


def _make_slide_image(path: Path) -> Path:
    img = Image.new("RGB", (1080, 1350), color=(240, 236, 228))
    img.save(path, format="JPEG")
    return path


def _rijksmuseum_sk_a_3931() -> dict[str, object]:
    """Return raw metadata matching data/pool/pool_index.json for rijksmuseum_SK-A-3931."""
    return {
        "canonical_id": "rijksmuseum_SK-A-3931",
        "source_key": "rijksmuseum_SK-A-3931",
        "source": "rijksmuseum",
        "artist": "François André Vincent (mentioned on object)",
        "title": "Portrait of a Man",
        "date": "c. 1795",
        "institution": "Rijksmuseum, Amsterdam",
        "medium": "oil on canvas",
    }


def _inner_artworks() -> list[dict[str, object]]:
    return [
        {
            "id": "rijks_inner_1",
            "artist": "Johannes Vermeer",
            "title": "The Milkmaid",
            "year": "c. 1660",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
        },
        {
            "id": "ng_inner_2",
            "artist": "Pieter de Hooch",
            "title": "A Courtyard in Delft",
            "year": "1658",
            "medium": "Oil on canvas",
            "museum": "National Gallery",
        },
        {
            "id": "rijks_inner_3",
            "artist": "Rembrandt van Rijn",
            "title": "The Night Watch",
            "year": "1642",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
        },
    ]


def _build_caption(
    artworks: list[dict[str, object]],
    *,
    hook: str = "Neoclassical portraits reveal quiet shifts in pose and dress.",
    narrative: str = "Across these paintings, light settles on fabric, gesture, and architectural framing.",
    cover_line: str = "",
) -> str:
    credits = format_ordered_museum_credits(artworks)
    parts = [hook, narrative, credits, "#ArtHistory #MuseumCollection #PortraitPainting"]
    if cover_line:
        parts.append(cover_line)
    return "\n\n".join(parts)


def test_preserves_qualified_museum_attribution_and_passes_real_rijks_cover(tmp_path):
    cover = _rijksmuseum_sk_a_3931()
    artworks = _inner_artworks()
    slides = [_make_slide_image(tmp_path / f"slide_{i}.jpg") for i in range(4)]

    cover_line = format_cover_credit(cover)
    # Viewer credits drop the catalogue note; the raw museum record keeps it.
    assert "(mentioned on object)" not in cover_line
    assert cover["artist"] == "François André Vincent (mentioned on object)"
    assert cover_line == (
        "Cover: François André Vincent, Portrait of a Man, "
        "c. 1795, oil on canvas, rijksmuseum"
    )

    caption = _build_caption(artworks, cover_line=cover_line)
    res = run_carousel_preflight(
        slides,
        caption,
        artworks,
        published_ids=set(),
        cover_artwork=cover,
    )
    assert res.passed is True, res.errors

    # Institution form (e.g., when museum field is populated from institution) also passes.
    inst_cover_line = (
        "Cover: François André Vincent, Portrait of a Man, "
        "c. 1795, oil on canvas, Rijksmuseum, Amsterdam"
    )
    res_inst = run_carousel_preflight(
        slides,
        _build_caption(artworks, cover_line=inst_cover_line),
        artworks,
        published_ids=set(),
        cover_artwork=cover,
    )
    assert res_inst.passed is True, res_inst.errors


def test_normal_inner_slide_credit_with_qualified_attribution_passes(tmp_path):
    inner = _inner_artworks()
    inner[0] = {**_rijksmuseum_sk_a_3931(), "museum": "Rijksmuseum, Amsterdam"}
    slides = [_make_slide_image(tmp_path / f"inner_{i}.jpg") for i in range(4)]

    caption = _build_caption(inner)
    assert "1. François André Vincent, Portrait of a Man" in caption
    assert "(mentioned on object)" not in caption

    res = run_carousel_preflight(slides, caption, inner, published_ids=set())
    assert res.passed is True, res.errors


def test_narrative_prose_still_catches_mentioned_on_object(tmp_path):
    cover = _rijksmuseum_sk_a_3931()
    artworks = _inner_artworks()
    slides = [_make_slide_image(tmp_path / f"prose_{i}.jpg") for i in range(4)]

    caption = _build_caption(
        artworks,
        narrative="The inscription mentioned on object points to a late eighteenth-century studio.",
        cover_line=format_cover_credit(cover),
    )
    res = run_carousel_preflight(
        slides,
        caption,
        artworks,
        published_ids=set(),
        cover_artwork=cover,
    )
    assert res.passed is False
    assert "ai_slop:mentioned on object" in res.errors


def test_arbitrary_or_fake_cover_line_cannot_bypass_preflight(tmp_path):
    cover = _rijksmuseum_sk_a_3931()
    artworks = _inner_artworks()
    slides = [_make_slide_image(tmp_path / f"fake_{i}.jpg") for i in range(4)]

    # 1. Arbitrary prose prefixed with Cover: when cover_artwork is None
    res_no_cover_prose = run_carousel_preflight(
        slides,
        _build_caption(
            artworks,
            cover_line="Cover: This timeless beauty (mentioned on object) invites the viewer.",
        ),
        artworks,
        published_ids=set(),
        cover_artwork=None,
    )
    assert res_no_cover_prose.passed is False
    assert "ai_slop:mentioned on object" in res_no_cover_prose.errors
    assert "ai_slop:timeless beauty" in res_no_cover_prose.errors

    # 2. Structured-looking fake Cover: line when cover_artwork is None
    res_no_cover_fake = run_carousel_preflight(
        slides,
        _build_caption(
            artworks,
            cover_line="Cover: Fake Artist (mentioned on object), Fake Title, 1795, oil on canvas, Rijksmuseum",
        ),
        artworks,
        published_ids=set(),
        cover_artwork=None,
    )
    assert res_no_cover_fake.passed is False
    assert "ai_slop:mentioned on object" in res_no_cover_fake.errors

    # 3. Mismatched Cover: line when real cover_artwork is provided
    res_mismatch = run_carousel_preflight(
        slides,
        _build_caption(
            artworks,
            cover_line="Cover: Someone Else (mentioned on object), Other Work, 1795, oil on canvas, Rijksmuseum",
        ),
        artworks,
        published_ids=set(),
        cover_artwork=cover,
    )
    assert res_mismatch.passed is False
    assert "ai_slop:mentioned on object" in res_mismatch.errors

    # 4. Real Cover: line plus an extra Cover: line smuggling slop
    res_double = run_carousel_preflight(
        slides,
        _build_caption(
            artworks,
            cover_line=f"{format_cover_credit(cover)}\nCover: A timeless beauty on canvas",
        ),
        artworks,
        published_ids=set(),
        cover_artwork=cover,
    )
    assert res_double.passed is False
    assert "ai_slop:timeless beauty" in res_double.errors


def test_editorial_quality_gate_handles_real_cover_and_rejects_prose_slop(tmp_path):
    cover = _rijksmuseum_sk_a_3931()
    artworks = _inner_artworks()
    slides = [_make_slide_image(tmp_path / f"gate_{i}.jpg") for i in range(4)]
    topic = {
        "topic_id": "neoclassical_portraits",
        "title_en": "Neoclassical Portraits in Late Eighteenth-Century Europe",
        "description_en": "Seated portraits showing classical architectural ornament and silk dress.",
        "category": "portraits",
        "format_type": "theme",
    }

    # Studio calls evaluate_editorial_quality without cover_artwork: structured Cover: passes
    clean_caption = _build_caption(artworks, cover_line=format_cover_credit(cover))
    report_studio = evaluate_editorial_quality(
        topic=topic,
        artworks=artworks,
        caption_en=clean_caption,
        cover_family="hero_triptych",
        palette="light",
        cover_headline="Neoclassical Portraits of 1795",
        slide_paths=slides,
        technical_preflight_passed=True,
    )
    assert report_studio.checks["caption_originality"] is True, report_studio.blocking_reasons

    # Prose containing "mentioned on object" still fails caption_originality
    prose_caption = _build_caption(
        artworks,
        narrative="The note mentioned on object records the sitter's coat.",
        cover_line=format_cover_credit(cover),
    )
    report_prose = evaluate_editorial_quality(
        topic=topic,
        artworks=artworks,
        caption_en=prose_caption,
        cover_family="hero_triptych",
        palette="light",
        cover_headline="Neoclassical Portraits of 1795",
        cover_artwork=cover,
        slide_paths=slides,
        technical_preflight_passed=True,
    )
    assert report_prose.checks["caption_originality"] is False
    assert any("ai_slop:mentioned on object" in r for r in report_prose.blocking_reasons)

    # Arbitrary Cover: line smuggling slop fails caption_originality
    fake_cover_caption = _build_caption(
        artworks,
        cover_line="Cover: This timeless beauty, a masterpiece, 1795, oil on canvas, Rijksmuseum",
    )
    report_fake = evaluate_editorial_quality(
        topic=topic,
        artworks=artworks,
        caption_en=fake_cover_caption,
        cover_family="hero_triptych",
        palette="light",
        cover_headline="Neoclassical Portraits of 1795",
        slide_paths=slides,
        technical_preflight_passed=True,
    )
    assert report_fake.checks["caption_originality"] is False
