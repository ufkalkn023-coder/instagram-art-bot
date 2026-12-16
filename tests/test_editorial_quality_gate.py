"""Tests for the independent 12-check Editorial Quality Gate."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.carousel_copy import build_curatorial_caption_bundle
from src.editorial_quality_gate import (
    CHECK_WEIGHTS,
    EditorialQualityReport,
    evaluate_editorial_quality,
)


def _valid_topic(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "topic_id": "year_1889_paintings",
        "title_en": "What Artists Painted in 1889",
        "title_tr": "1889 Yilinda Ressamlar Neler Resmetti",
        "category": "specific_year",
        "format_type": "C",
        "description_en": "A verified snapshot of museum paintings dated precisely to 1889.",
        "description_tr": "Kesin olarak 1889 yilina tarihlenen muze resimlerinden olusan secki.",
        "selection_criteria": {
            "search_queries": ["1889"],
            "exact_year": 1889,
            "min_works": 3,
            "target_works": 4,
        },
        "potential_sources": ["met", "aic", "cleveland"],
        "cover_family": "timeline_cover",
        "palette": "ink_black",
    }
    base.update(overrides)
    return base


def _valid_artworks() -> list[dict[str, object]]:
    return [
        {
            "canonical_id": "met_436535",
            "artist": "Vincent van Gogh",
            "title": "Wheat Field with Cypresses",
            "year": "1889",
            "medium": "Oil on canvas",
            "museum": "Metropolitan Museum of Art",
            "image_url": "https://images.metmuseum.org/CRDImages/ep/original/DT1567.jpg",
            "image_width": 1600,
            "image_height": 1280,
            "public_domain": True,
            "inclusion_reason_en": "Dated precisely to 1889. Public-domain record from Metropolitan Museum of Art.",
            "inclusion_reason_tr": "Kesin olarak 1889 yilina tarihleniyor. Metropolitan Museum of Art kaydi.",
        },
        {
            "canonical_id": "aic_28067",
            "artist": "Claude Monet",
            "title": "Stacks of Wheat (End of Summer)",
            "year": "1889",
            "medium": "Oil on canvas",
            "museum": "Art Institute of Chicago",
            "image_url": "https://www.artic.edu/iiif/2/example/full/1600,/0/default.jpg",
            "image_width": 1600,
            "image_height": 1060,
            "is_public_domain": True,
            "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
            "inclusion_reason_en": "Dated precisely to 1889. Public-domain record from Art Institute of Chicago.",
            "inclusion_reason_tr": "Kesin olarak 1889 yilina tarihleniyor. Art Institute of Chicago kaydi.",
        },
        {
            "canonical_id": "cleveland_1916_1044",
            "artist": "John Singer Sargent",
            "title": "Portrait Study in 1889",
            "year": "1889",
            "medium": "Oil on canvas",
            "museum": "Cleveland Museum of Art",
            "image_url": "https://openaccess-cdn.clevelandart.org/1916.1044/1916.1044_web.jpg",
            "image_width": 1200,
            "image_height": 1500,
            "rights_status": "CC0",
            "inclusion_reason_en": "Dated precisely to 1889. Public-domain record from Cleveland Museum of Art.",
            "inclusion_reason_tr": "Kesin olarak 1889 yilina tarihleniyor. Cleveland Museum of Art kaydi.",
        },
    ]


def _make_slides(tmp_path: Path, count: int = 4, size: tuple[int, int] = (1080, 1350)) -> list[Path]:
    paths: list[Path] = []
    for idx in range(count):
        p = tmp_path / f"slide_{idx + 1}.jpg"
        Image.new("RGB", size, (240, 236, 228)).save(p, format="JPEG")
        paths.append(p)
    return paths


def test_passing_curatorial_carousel_is_ready_for_publish(tmp_path: Path):
    topic = _valid_topic()
    artworks = _valid_artworks()
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
    slides = _make_slides(tmp_path, count=4)

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="timeline_cover",
        palette="ink_black",
        memory_entries=(),
        slide_paths=slides,
        technical_preflight_passed=True,
    )

    assert isinstance(report, EditorialQualityReport)
    assert report.passed is True
    assert report.ready_for_publish is True
    assert report.verdict == "pass"
    # Every binary check passes, but the works qualify only by their date (no title or
    # subject-tag evidence), so the graded score stays below a flat 100.
    assert 85 <= report.score < 100
    assert report.dimension_scores["evidence_sufficiency"] < 1.0
    assert set(report.checks) == set(CHECK_WEIGHTS)
    assert all(report.checks.values())
    assert report.blocking_reasons == []
    payload = report.to_dict()
    assert payload["passed"] is True
    assert payload["ready_for_publish"] is True


def test_ready_for_publish_false_when_technical_preflight_failed():
    topic = _valid_topic()
    artworks = _valid_artworks()
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="timeline_cover",
        palette="ink_black",
        technical_preflight_passed=False,
    )

    assert report.passed is True
    assert report.ready_for_publish is False
    assert any("technical_preflight_failed" in reason for reason in report.blocking_reasons)


def test_generic_catalogue_title_fails_even_when_technical_preflight_passes():
    topic = _valid_topic(
        topic_id="generic_catalogue",
        title_en="Quiet Works from Museum Collections",
        title_tr="Muze Koleksiyonlarindan Sessiz Eserler",
    )
    artworks = _valid_artworks()
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="minimal_gallery",
        palette="warm_ivory",
        technical_preflight_passed=True,
    )

    assert report.checks["topic_interest"] is False
    assert report.checks["headline_specificity"] is False
    assert report.checks["non_random_collection"] is False
    assert report.passed is False
    assert report.ready_for_publish is False


def test_mechanical_caption_fails_caption_originality():
    topic = _valid_topic()
    artworks = _valid_artworks()
    mechanical_caption = (
        "4 museum works brought together across 2 collections.\n\n"
        "Drawn from Metropolitan Museum of Art and Art Institute of Chicago, "
        "these 4 works compare how artists handle light, framing, and surface.\n\n"
        "1. Vincent van Gogh, Wheat Field with Cypresses, 1889, Oil on canvas, Metropolitan Museum of Art\n"
        "2. Claude Monet, Stacks of Wheat (End of Summer), 1889, Oil on canvas, Art Institute of Chicago\n"
        "3. John Singer Sargent, Portrait Study in 1889, 1889, Oil on canvas, Cleveland Museum of Art\n\n"
        "#ArtHistory #MuseumArt #OilPainting"
    )

    report = evaluate_editorial_quality(
        topic,
        artworks,
        mechanical_caption,
        cover_family="timeline_cover",
        palette="ink_black",
        technical_preflight_passed=True,
    )

    assert report.checks["caption_originality"] is False
    assert report.passed is False
    assert report.ready_for_publish is False
    assert any("caption_originality" in reason for reason in report.blocking_reasons)


def test_missing_inclusion_reason_and_approximate_exact_year_fail():
    topic = _valid_topic()
    artworks = _valid_artworks()
    artworks[0]["year"] = "ca. 1889"
    artworks[1].pop("inclusion_reason_en", None)
    artworks[1].pop("inclusion_reason", None)
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="timeline_cover",
        palette="ink_black",
        technical_preflight_passed=True,
    )

    assert report.checks["artwork_topic_relevance"] is False
    assert report.checks["historical_grounding"] is False
    assert report.passed is False
    assert report.ready_for_publish is False


def test_speculative_causality_fails_historical_grounding():
    topic = _valid_topic()
    artworks = _valid_artworks()
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
    speculative_caption = (
        caption_result.caption_en
        + "\n\nThis brushstroke proves the artist felt deep regret about Paris."
    )

    report = evaluate_editorial_quality(
        topic,
        artworks,
        speculative_caption,
        cover_family="timeline_cover",
        palette="ink_black",
        technical_preflight_passed=True,
    )

    assert report.checks["historical_grounding"] is False
    assert report.passed is False
    assert report.ready_for_publish is False


def test_semantic_duplicate_topic_in_memory_fails_repetition_clear():
    topic = _valid_topic(
        topic_id="solitude_in_night_rooms",
        title_en="Lonely Figures in Midnight Rooms",
        title_tr="Gece Yarisi Odalarindaki Yalniz Figurler",
        category="emotion_human",
        selection_criteria={
            "search_queries": ["alone", "night", "interior"],
            "required_keywords": ["night", "room"],
        },
    )
    artworks = _valid_artworks()
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
    memory_entries = [
        {
            "topic_id": "prev_solitude_night",
            "title_en": "Solitude Inside Nocturne Interiors",
            "artwork_ids": ["old_1", "old_2", "old_3"],
            "category": "emotion_human",
            "cover_family": "question_cover",
            "palette": "midnight_blue",
            "published_at": "2026-11-01T10:00:00Z",
        }
    ]

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="full_bleed",
        palette="warm_ivory",
        memory_entries=memory_entries,
        technical_preflight_passed=True,
    )

    assert report.checks["repetition_clear"] is False
    assert report.passed is False
    assert report.ready_for_publish is False


def test_non_public_domain_artwork_fails_rights_verified():
    topic = _valid_topic()
    artworks = _valid_artworks()
    artworks[2]["rights_status"] = "IN_COPYRIGHT"
    artworks[2]["public_domain"] = False
    caption_result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)

    report = evaluate_editorial_quality(
        topic,
        artworks,
        caption_result.caption_en,
        cover_family="timeline_cover",
        palette="ink_black",
        technical_preflight_passed=True,
    )

    assert report.checks["rights_verified"] is False
    assert report.passed is False
    assert report.ready_for_publish is False


# Owner decision 2026-12-16 (backlog #298): for work-first topics the topic-fit checks are the
# image-reading review's call; everything else stays hard.
def _work_first_report(tmp_path: Path, **topic_overrides: object):
    fields: dict[str, object] = {
        "topic_id": "work_first_dogs-01", "title_en": "Nobody looks at the dog",
        "description_en": "In each painting a dog lies on the floor and none of the people looks at it.",
        "category": "work_first", "format_type": "", "selection_criteria": {"search_queries": ["dog"]}}
    topic = _valid_topic(**{**fields, **topic_overrides})
    artworks = _valid_artworks()  # wheat fields and a portrait: no dog in any record
    caption = build_curatorial_caption_bundle(_valid_topic(), artworks, allow_gemini=False).caption_en
    return evaluate_editorial_quality(
        topic, artworks, caption, cover_family="timeline_cover", palette="ink_black",
        cover_headline="Nobody looks at the dog", slide_paths=_make_slides(tmp_path, count=4),
        technical_preflight_passed=True)


def test_work_first_topic_fit_checks_are_review_judged(tmp_path: Path):
    report = _work_first_report(tmp_path)
    judged = [w for w in report.warnings if w.startswith("review_judged:")]
    assert report.passed is True and report.ready_for_publish is True and report.verdict == "pass"
    assert {w.split(":")[1] for w in judged} >= {"topic_interest", "cover_topic_relevance", "narrative_coherence"}
    assert report.checks["cover_topic_relevance"] is False  # the check result itself stays honest
    assert not any(r.startswith(("topic_interest", "cover_topic_relevance", "narrative_coherence"))
                   for r in report.blocking_reasons)


def test_same_works_under_a_written_topic_still_fail(tmp_path: Path):
    report = _work_first_report(tmp_path, category="shared_motif")
    assert report.passed is False
    assert any(r.startswith("cover_topic_relevance") for r in report.blocking_reasons)


def test_work_first_rights_and_text_checks_stay_hard(tmp_path: Path):
    topic = _valid_topic(topic_id="work_first_dogs-01", title_en="Nobody looks at the dog",
                         description_en="Dogs nobody looks at.", category="work_first",
                         selection_criteria={"search_queries": ["dog"]})
    artworks = _valid_artworks()
    artworks[0] = {**artworks[0], "public_domain": False}
    report = evaluate_editorial_quality(
        topic, artworks, "A caption — with an em dash.", cover_family="timeline_cover", palette="ink_black",
        cover_headline="Nobody looks at the dog", slide_paths=_make_slides(tmp_path, count=4),
        technical_preflight_passed=True)
    assert report.passed is False
    assert any(r.startswith("rights_verified") for r in report.blocking_reasons)
    assert any(r.startswith("caption_originality") for r in report.blocking_reasons)
