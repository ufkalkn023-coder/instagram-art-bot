"""Focused tests for Artfolio cover headline editor, headline_specificity, Studio sync, and fallback."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image

from src.carousel_copy import CarouselCopyBundle, build_curatorial_caption_bundle
from src.carousel_studio_server import CarouselStudioService
from src.cover_headline_editor import (
    generate_cover_headline,
    is_portable_generic_headline,
    resolve_cover_headline_from_brief,
    sync_headline_grounding_to_selection,
)
from src.editorial_quality_gate import evaluate_editorial_quality


def _make_image(path: Path, color: tuple[int, int, int] = (120, 90, 70)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 1500), color).save(path, format="JPEG", quality=90)
    return path


def _sample_topic() -> dict[str, Any]:
    return {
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


def _sample_artworks(tmp_path: Path, *, with_images: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cover_img = _make_image(tmp_path / "cover.jpg", (40, 60, 90)) if with_images else None
    colors = [(160, 120, 60), (60, 110, 140), (140, 80, 90), (80, 130, 100)]
    cover = {
        "id": "met_cover_1",
        "canonical_id": "met_cover_1",
        "artist": "Vincent van Gogh",
        "title": "Cypresses",
        "year": "1889",
        "medium": "Oil on canvas",
        "museum": "The Metropolitan Museum of Art",
        "image_width": 1200,
        "image_height": 1500,
        "public_domain": True,
        "source_url": "https://www.metmuseum.org/art/collection/search/436535",
        "inclusion_reason_en": "Dated precisely to 1889.",
    }
    if cover_img is not None:
        cover["image_path"] = str(cover_img)

    specs = [
        ("met_a", "Vincent van Gogh", "Wheat Field with Cypresses", "1889"),
        ("aic_b", "Claude Monet", "Stacks of Wheat (End of Summer)", "1889"),
        ("cma_c", "John Singer Sargent", "Portrait Study in 1889", "1889"),
        ("met_d", "Paul Gauguin", "Ia Orana Maria Study", "1889"),
    ]
    artworks: list[dict[str, Any]] = []
    for idx, (aid, artist, title, year) in enumerate(specs):
        art: dict[str, Any] = {
            "id": aid,
            "canonical_id": aid,
            "artist": artist,
            "title": title,
            "year": year,
            "medium": "Oil on canvas",
            "museum": "The Metropolitan Museum of Art",
            "image_width": 1200,
            "image_height": 1500,
            "public_domain": True,
            "source_url": f"https://www.metmuseum.org/art/collection/search/{100 + idx}",
            "inclusion_reason_en": f"Dated precisely to {year}. Public-domain museum record.",
        }
        if with_images:
            art["image_path"] = str(_make_image(tmp_path / f"{aid}.jpg", colors[idx]))
        artworks.append(art)
    return cover, artworks


class _FakeModels:
    def __init__(self, response_payload: dict[str, Any]) -> None:
        self.response_payload = response_payload
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        return SimpleNamespace(text=json.dumps(self.response_payload, ensure_ascii=False))


class _FakeGeminiClient:
    def __init__(self, response_payload: dict[str, Any]) -> None:
        self.models = _FakeModels(response_payload)


def test_headline_specificity_evaluates_rendered_cover_headline_not_topic_title(tmp_path: Path):
    topic = _sample_topic()
    _, artworks = _sample_artworks(tmp_path, with_images=True)
    caption = build_curatorial_caption_bundle(topic, artworks[:3], allow_gemini=False).caption_en

    # Portable generic cover_headline MUST fail even though topic["title_en"] is specific
    generic_report = evaluate_editorial_quality(
        topic,
        artworks[:3],
        caption,
        cover_family="timeline_cover",
        palette="ink_black",
        cover_headline="Where Does the Light Go?",
        technical_preflight_passed=True,
    )
    assert generic_report.checks["topic_interest"] is True
    assert generic_report.checks["headline_specificity"] is False
    assert generic_report.passed is False

    # Em-dash on rendered cover_headline MUST fail
    em_dash_report = evaluate_editorial_quality(
        topic,
        artworks[:3],
        caption,
        cover_family="timeline_cover",
        palette="ink_black",
        cover_headline="Wheat Fields — Painted in 1889",
        technical_preflight_passed=True,
    )
    assert em_dash_report.checks["headline_specificity"] is False

    # Work-specific rendered cover_headline MUST pass
    specific_report = evaluate_editorial_quality(
        topic,
        artworks[:3],
        caption,
        cover_family="timeline_cover",
        palette="ink_black",
        cover_headline="Cypresses and Haystacks Painted in 1889",
        technical_preflight_passed=True,
    )
    assert specific_report.checks["headline_specificity"] is True
    assert specific_report.passed is True


def test_portable_generic_headline_detector():
    assert is_portable_generic_headline("Where Does the Light Go?") is True
    assert is_portable_generic_headline("What Makes A Color Loud?") is True
    assert is_portable_generic_headline("Studies in Color and Shadow") is True
    assert is_portable_generic_headline("A Yellow Wall, Then One Book") is False
    assert is_portable_generic_headline("When Sunset Survives Under Skaters' Feet") is False


def test_gemini_multimodal_sends_real_images_and_grounds_payoff_slides(tmp_path: Path):
    topic = _sample_topic()
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    fake_client = _FakeGeminiClient(
        {
            "grounded": True,
            "headline_en": "Cypresses and Wheat Under 1889 Skies",
            "headline_tr": "1889 Gokyuzu Altinda Serviler ve Bugday Tarlalari",
            "evidence_summary": "Van Gogh's cypresses on Slide 2 pair with Monet's stacked wheat on Slide 3, both dated 1889.",
            "evidence_type": "visual_and_museum_record",
            "payoff_artworks": [
                {"artwork_id": "met_a", "payoff_note": "Dark cypresses cut vertically across the bright 1889 sky."},
                {"artwork_id": "aic_b", "payoff_note": "Monet's 1889 wheat stacks anchor the horizon in warm shadow."},
            ],
            "review_reason_en": "",
            "review_reason_tr": "",
        }
    )

    result = generate_cover_headline(
        topic,
        artworks,
        cover_artwork=cover,
        allow_gemini=True,
        client=fake_client,
    )

    assert result["status"] == "grounded"
    assert result["model"] == "gemini-4-hydrogen"
    assert fake_client.models.calls[0]["config"].thinking_config.thinking_level.value == "MEDIUM"
    assert result["source"] == "existing_gemini_multimodal"
    assert result["visual_access"] == "images_sent"
    assert result["images_sent_count"] == 5
    assert result["total_artworks_count"] == 5
    assert result["headline_en"] == "Cypresses and Wheat Under 1889 Skies"
    assert result["headline_tr"] == "1889 Gokyuzu Altinda Serviler ve Bugday Tarlalari"
    payoffs = result["grounding"]["payoff_artworks"]
    assert [(p["artwork_id"], p["slide_number"]) for p in payoffs] == [("met_a", 2), ("aic_b", 3)]
    # Verify actual image parts were transmitted to the model
    sent_contents = fake_client.models.calls[0]["contents"]
    assert len(sent_contents) == 2 + 5 * 2


def test_gemini_metadata_only_rejects_unseen_visual_claims(tmp_path: Path):
    topic = _sample_topic()
    cover, artworks = _sample_artworks(tmp_path, with_images=False)
    fake_client = _FakeGeminiClient(
        {
            "grounded": True,
            "headline_en": "Cypresses and Wheat Under 1889 Skies",
            "headline_tr": "1889 Gokyuzu Altinda Serviler",
            "evidence_summary": "Claims a visible blue brushstroke despite no image access.",
            "evidence_type": "visual_observation",
            "payoff_artworks": [
                {"artwork_id": "met_a", "payoff_note": "Unseen detail claimed as visual observation."}
            ],
            "review_reason_en": "",
            "review_reason_tr": "",
        }
    )

    result = generate_cover_headline(
        topic,
        artworks,
        cover_artwork=cover,
        allow_gemini=True,
        client=fake_client,
    )

    assert result["visual_access"] == "metadata_only"
    assert result["images_sent_count"] == 0
    assert result["status"] == "needs_review"
    assert "unseen_visual_claim_in_metadata_only" in result["issues"]


def test_fallback_without_model_or_brief_never_fabricates_grounding(tmp_path: Path, monkeypatch):
    topic = _sample_topic()
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    monkeypatch.delenv("GOOGLE_GEMINI_API_KEY", raising=False)

    disabled = generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=False)
    assert disabled["status"] == "needs_review"
    assert disabled["grounding"] is None
    assert "model_disabled" in disabled["issues"]

    unavailable = generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=True)
    assert unavailable["status"] == "needs_review"
    assert unavailable["grounding"] is None
    assert "model_unavailable" in unavailable["issues"]

    # Editorial brief without grounding keeps headline but flags needs_review
    partial_brief = resolve_cover_headline_from_brief(
        {"headline": "Cypresses and Wheat in 1889"},
        artworks=artworks,
        cover_artwork=cover,
    )
    assert partial_brief["status"] == "needs_review"
    assert partial_brief["headline_en"] == "Cypresses and Wheat in 1889"
    assert "missing_grounding" in partial_brief["issues"]


def test_studio_syncs_grounding_on_reorder_remove_and_manual_headline_edit(tmp_path: Path):
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    topic = _sample_topic()
    brief = {
        "headline": "Cypresses and Haystacks Painted in 1889",
        "headline_tr": "1889'da Resmedilen Serviler ve Saman Yiginlari",
        "headline_grounding": {
            "evidence_summary": "Compares Van Gogh's cypresses with Monet's wheat stacks from 1889.",
            "evidence_type": "visual_and_museum_record",
            "visual_access": "local_brief",
            "payoff_artworks": [
                {"artwork_id": "met_a", "payoff_note": "Van Gogh cypresses."},
                {"artwork_id": "aic_b", "payoff_note": "Monet wheat stacks."},
            ],
        },
    }
    headline_editor = resolve_cover_headline_from_brief(brief, artworks=artworks, cover_artwork=cover)
    assert headline_editor["status"] == "grounded"

    bundle = CarouselCopyBundle(
        cover_headline=brief["headline"],
        opening_hook="Two 1889 landscapes measure the same year through cypresses and stacked wheat.",
        narrative_paragraph="Van Gogh and Monet anchor the opening sequence before Sargent and Gauguin shift the register.",
        hashtags=["#ArtHistory", "#1889"],
    )

    service = CarouselStudioService(
        tmp_path / "studio",
        draft_generator=lambda: {
            "topic": topic,
            "cover_artwork": cover,
            "artworks": artworks,
            "copy_bundle": bundle,
            "cover_template": "classic_dark",
            "palette": "charcoal",
            "cover_headline_editor": headline_editor,
        },
    )

    pkg = service.generate_drafts()[0]
    pkg_id = pkg["id"]
    initial_payoffs = pkg["cover_headline_editor"]["grounding"]["payoff_artworks"]
    assert [(p["artwork_id"], p["slide_number"]) for p in initial_payoffs] == [("met_a", 2), ("aic_b", 3)]

    # 1. Reorder artworks: move met_a from index 0 (Slide 2) to index 2 (Slide 4)
    reordered = service.update_slides(
        pkg_id,
        {"action": "reorder", "order": ["aic_b", "cma_c", "met_a", "met_d"]},
    )
    reordered_payoffs = reordered["cover_headline_editor"]["grounding"]["payoff_artworks"]
    assert reordered["cover_headline_editor"]["status"] == "grounded"
    assert [(p["artwork_id"], p["slide_number"]) for p in reordered_payoffs] == [("met_a", 4), ("aic_b", 2)]

    # 2. Remove a payoff artwork (met_a) -> must flag needs_review and not point to wrong slide
    removed = service.update_slides(pkg_id, {"action": "remove", "artwork_id": "met_a"})
    assert removed["cover_headline_editor"]["status"] == "needs_review"
    assert "payoff_artwork_removed" in removed["cover_headline_editor"]["issues"]
    by_id = {p["artwork_id"]: p for p in removed["cover_headline_editor"]["grounding"]["payoff_artworks"]}
    assert by_id["met_a"]["present"] is False
    assert by_id["met_a"]["slide_number"] is None
    assert by_id["aic_b"]["present"] is True
    assert by_id["aic_b"]["slide_number"] == 2

    # 3. Manual cover headline edit -> flags needs_review so old grounding is not misapplied
    edited = service.update_style(pkg_id, {"cover_headline": "Four 1889 Works From Museum Vaults"})
    assert edited["cover_headline_editor"]["status"] == "needs_review"
    assert edited["cover_headline_editor"]["source"] == "manual_studio_edit"
    assert edited["cover_headline_editor"]["headline_en"] == "Four 1889 Works From Museum Vaults"
    assert "headline_changed_since_grounding" in edited["cover_headline_editor"]["issues"]


def test_legacy_package_without_headline_editor_loads_cleanly():
    legacy_dir = Path("data/studio")
    if not (legacy_dir / "packages" / "pkg-08e05902" / "manifest.json").is_file():
        return
    service = CarouselStudioService(legacy_dir)
    pkg = service.get_package("pkg-08e05902")
    assert pkg["id"] == "pkg-08e05902"
    assert "cover_headline_editor" not in pkg
    assert sync_headline_grounding_to_selection(None, pkg["artworks"]) is None


def test_headline_editor_returns_three_candidates_from_one_call(tmp_path: Path):
    """Launch prep 2026-12-09: three title candidates, first one used by default, one call."""
    topic = _sample_topic()
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    fake_client = _FakeGeminiClient(
        {
            "grounded": True,
            "headline_en": "Cypresses and Wheat Under 1889 Skies",
            "headline_tr": "1889 Gokyuzu Altinda Serviler ve Bugday Tarlalari",
            "evidence_summary": "Van Gogh's cypresses on Slide 2 pair with Monet's stacked wheat on Slide 3, both dated 1889.",
            "evidence_type": "visual_and_museum_record",
            "payoff_artworks": [
                {"artwork_id": "met_a", "payoff_note": "Dark cypresses cut vertically across the bright 1889 sky."},
            ],
            "alternative_headlines": [
                {"headline_en": "Two Painters, One Summer of 1889",
                 "headline_tr": "Iki Ressam, 1889 Yazi",
                 "angle": "Same year, two farms: cypress against wheat stacks."},
                {"headline_en": "You Won't Believe These Shocking Skies!",
                 "headline_tr": "Inanamayacaksiniz",
                 "angle": "Clickbait."},
                {"headline_en": "Dark Cypress, Golden Stack",
                 "headline_tr": "Koyu Servi, Altin Yigin",
                 "angle": "Vertical dark form against a warm horizontal mass."},
            ],
            "review_reason_en": "",
            "review_reason_tr": "",
        }
    )
    result = generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=True, client=fake_client)
    assert len(fake_client.models.calls) == 1
    assert result["status"] == "grounded"
    candidates = result["headline_candidates"]
    assert [c["headline_en"] for c in candidates] == [
        "Cypresses and Wheat Under 1889 Skies",
        "Two Painters, One Summer of 1889",
        "Dark Cypress, Golden Stack",
    ]
    assert candidates[0]["headline_en"] == result["headline_en"]
    assert result["rejected_headline_candidates"][0]["headline_en"].startswith("You Won't Believe")
    assert "clickbait" in result["rejected_headline_candidates"][0]["issues"]


def test_clickbait_headlines_are_flagged():
    from src.cover_headline_editor import validate_cover_headline_text

    assert "clickbait" in validate_cover_headline_text("The Secret Nobody Tells You About Rembrandt")
    assert "clickbait" in validate_cover_headline_text("Shocking Light in Delft")
    assert "clickbait" not in validate_cover_headline_text("Night Watch, Seen From the Drum")


def _model_payload(main: str, alternatives: list[str]) -> dict[str, Any]:
    return {
        "grounded": True,
        "headline_en": main,
        "headline_tr": "Ana baslik",
        "evidence_summary": "Van Gogh's cypresses on Slide 2 pair with Monet's stacked wheat on Slide 3, both dated 1889.",
        "evidence_type": "visual_and_museum_record",
        "payoff_artworks": [
            {"artwork_id": "met_a", "payoff_note": "Dark cypresses cut vertically across the bright 1889 sky."},
        ],
        "alternative_headlines": [
            {"headline_en": text, "headline_tr": f"Alternatif {i}", "angle": "Same selection, other angle."}
            for i, text in enumerate(alternatives, start=1)
        ],
        "review_reason_en": "",
        "review_reason_tr": "",
    }


def test_headline_names_topic_matches_editorial_gate_terms():
    """Launch prep 2026-12-09: one shared rule for 'the headline names what the works show'."""
    from src.curatorial_relevance import build_topic_profile, headline_names_topic

    daoist = build_topic_profile(
        {"topic_id": "religion_x", "title_en": "Daoist Immortals", "category": "religion",
         "search_queries": ["Daoist immortals"]}
    )
    assert not headline_names_topic("From Cloud Courts to Cliffside Weiqi", daoist)
    assert headline_names_topic("Where Daoist Masters Vanish Into Ink Mountains", daoist)
    year = build_topic_profile(_sample_topic())
    assert headline_names_topic("Two Painters, One Summer of 1889", year)
    assert not headline_names_topic("Dark Cypress, Golden Stack", year)


def test_topic_aligned_alternative_becomes_default_headline(tmp_path: Path):
    """A cover whose headline, subtitle and credit line all miss the topic is blocked by the
    editorial gate (title_content_alignment, K4); when the credit line does not name the topic,
    an aligned alternative from the same call becomes the default."""
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    topic = {**_sample_topic(), "topic_id": "religion_x", "title_en": "Daoist Immortals", "category": "religion",
             "selection_criteria": {"search_queries": ["Daoist immortals"]}}
    fake_client = _FakeGeminiClient(
        _model_payload("Dark Cypress, Golden Stack", ["Where Daoist Masters Vanish", "Wheat Against Cypress"])
    )
    result = generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=True, client=fake_client)
    assert len(fake_client.models.calls) == 1
    assert result["status"] == "grounded"
    assert result["headline_en"] == "Where Daoist Masters Vanish"
    assert result["headline_tr"] == "Alternatif 1"
    assert result["default_choice"] == "topic_aligned_alternative"
    assert result["model_main_headline_en"] == "Dark Cypress, Golden Stack"
    assert [c["headline_en"] for c in result["headline_candidates"]] == [
        "Where Daoist Masters Vanish",
        "Dark Cypress, Golden Stack",
        "Wheat Against Cypress",
    ]


def test_main_headline_stays_default_when_aligned_or_no_alternative_is(tmp_path: Path):
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    aligned = generate_cover_headline(
        _sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
        client=_FakeGeminiClient(_model_payload("Cypresses Under 1889 Skies", ["Two Painters, One Summer of 1889"])),
    )
    assert aligned["headline_en"] == "Cypresses Under 1889 Skies"
    assert aligned["default_choice"] == "model_main"
    none_aligned = generate_cover_headline(
        _sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
        client=_FakeGeminiClient(_model_payload("Dark Cypress, Golden Stack", ["Wheat Against Cypress"])),
    )
    assert none_aligned["headline_en"] == "Dark Cypress, Golden Stack"
    assert none_aligned["default_choice"] == "model_main"
    assert none_aligned["headline_candidates"][0]["headline_en"] == "Dark Cypress, Golden Stack"


def test_headline_prompt_names_the_topic_subject_terms(tmp_path: Path):
    """When no other cover field names the topic, the prompt states the gate's rule with the
    topic's own terms (K4)."""
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    topic = {**_sample_topic(), "topic_id": "religion_x", "title_en": "Daoist Immortals", "category": "religion",
             "selection_criteria": {"search_queries": ["Daoist immortals"]}}
    fake_client = _FakeGeminiClient(_model_payload("Daoist Immortals in Cloud Courts", []))
    generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=True, client=fake_client)
    prompt = fake_client.models.calls[0]["contents"][0]
    assert "headline_en must name it" in prompt
    assert "daoist" in prompt.lower() and "immortal" in prompt.lower()


def test_artist_alignment_uses_the_name_the_topic_title_uses():
    """'Rembrandt van Rijn' topics are titled 'Rembrandt', 'Pieter Bruegel the Elder' ones 'Bruegel':
    the gate must accept that name, not only the last token of the artist field."""
    from src.curatorial_relevance import build_topic_profile, headline_names_topic

    rembrandt = build_topic_profile({"topic_id": "artist_focus_rembrandt_van_rijn", "category": "artist_focus",
                                     "title_en": "Shadow and Face in Rembrandt's Portraits",
                                     "selection_criteria": {"artist": "Rembrandt van Rijn"}})
    assert headline_names_topic("When Rembrandt Painted Standing at Full Scale", rembrandt)
    assert not headline_names_topic("Gloves, a Fan, and a Single Carnation", rembrandt)
    bruegel = build_topic_profile({"topic_id": "artist_focus_bruegel", "category": "artist_focus",
                                   "title_en": "Crowded Worlds of Pieter Bruegel",
                                   "selection_criteria": {"artist": "Pieter Bruegel the Elder"}})
    assert headline_names_topic("Bruegel's Village Feasts", bruegel)
    cassatt = build_topic_profile({"topic_id": "artist_focus_mary_cassatt", "category": "artist_focus",
                                   "title_en": "Intimate Gestures in Mary Cassatt's Art",
                                   "selection_criteria": {"artist": "Mary Cassatt"}})
    assert not headline_names_topic("Mary at the Window", cassatt)


def test_headline_alignment_ignores_accents():
    """Topic terms are accent-folded; an accented name in the headline must still match
    (curated Zurbarán spec, 2026-12-13)."""
    from src.curatorial_relevance import build_topic_profile, headline_names_topic

    zurbaran = build_topic_profile({"topic_id": "series_barok_03", "category": "art_movement",
                                    "title_en": "Zurbaran and the Painting of Silence",
                                    "selection_criteria": {"artist": "Francisco de Zurbaran"}})
    assert headline_names_topic("Zurbarán painted silence one detail at a time", zurbaran)
    assert headline_names_topic("Zurbaran painted silence one detail at a time", zurbaran)
    durer = build_topic_profile({"topic_id": "artist_focus_albrecht_durer", "category": "artist_focus",
                                 "title_en": "Albrecht Dürer and the Printed Line",
                                 "selection_criteria": {"artist": "Albrecht Dürer"}})
    assert headline_names_topic("What Durer Cut Into Wood", durer)
    assert headline_names_topic("What Dürer Cut Into Wood", durer)


def test_invalid_headline_output_logs_failing_fields(tmp_path: Path, caplog):
    """Raw model text is not stored, so the warning must say which schema fields failed."""
    import logging

    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    payload = _model_payload("Cypresses Under 1889 Skies", ["Two Painters, One Summer of 1889"])
    payload["headline_en"] = "Cypresses " * 20
    with caplog.at_level(logging.WARNING, logger="src.cover_headline_editor"):
        result = generate_cover_headline(_sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
                                         client=_FakeGeminiClient(payload))
    assert result["issues"] == ["model_call_failed"]
    assert "headline_en:string_too_long" in caplog.text


def test_overlong_alternative_angle_is_clipped_not_fatal(tmp_path: Path):
    """Follow-up 2026-12-09, proven live (pkg-d95346f1): STOP, valid JSON, but a 246-char
    alternative angle broke maxLength 240 and the whole response, main headline included, was lost."""
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    payload = _model_payload("Cypresses Under 1889 Skies", ["Two Painters, One Summer of 1889", "Wheat Against Cypress"])
    payload["alternative_headlines"][1]["angle"] = ("Van Gogh's dark cypress and Monet's wheat stack face each "
                                                    "other across one summer of 1889 ") * 3
    result = generate_cover_headline(_sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
                                     client=_FakeGeminiClient(payload))
    assert result["status"] == "grounded"
    assert result["headline_en"] == "Cypresses Under 1889 Skies"
    angle = result["headline_candidates"][2]["angle"]
    assert 0 < len(angle) <= 240 and payload["alternative_headlines"][1]["angle"].startswith(angle)
    assert not angle.endswith(" ") and payload["alternative_headlines"][1]["angle"][len(angle)] == " "


def test_malformed_alternative_is_dropped_not_fatal(tmp_path: Path):
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    payload = _model_payload("Cypresses Under 1889 Skies", ["Two Painters, One Summer of 1889"])
    payload["alternative_headlines"].append({"headline_en": "Summer " * 30, "headline_tr": "x", "angle": "y"})
    payload["alternative_headlines"].append({"headline_en": "Wheat Against Cypress", "unexpected": 1})
    result = generate_cover_headline(_sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
                                     client=_FakeGeminiClient(payload))
    assert result["status"] == "grounded"
    assert [c["headline_en"] for c in result["headline_candidates"]] == [
        "Cypresses Under 1889 Skies", "Two Painters, One Summer of 1889"]


def test_headline_output_cap_leaves_room_for_thinking():
    """The 2026-12-09 stock lost a 1914 headline at exactly 4096 output tokens (thinking included);
    the same package used 3794 of 4096 in the follow-up diagnosis."""
    from src import cover_headline_editor

    assert cover_headline_editor.HEADLINE_MAX_OUTPUT_TOKENS >= 6144


def test_alternative_angle_clip_always_ends_on_a_whole_word():
    """Round 3 check: the clip cuts at the last whitespace (space, newline or tab) inside the
    limit, never inside a word, and drops trailing punctuation."""
    from src.cover_headline_editor import _ALT_ANGLE_MAX_CHARS, _clip_at_word

    words = ("silvery", "willows", "morning", "pond", "Ville-d'Avray", "light;")
    for sep in (" ", "\n", "\t", " \n "):
        text = sep.join(words[i % len(words)] for i in range(80))
        clipped = _clip_at_word(text, _ALT_ANGLE_MAX_CHARS)
        assert len(clipped) <= _ALT_ANGLE_MAX_CHARS
        assert text.startswith(clipped)
        assert text[len(clipped)].isspace() or text[len(clipped)] in ";,:", repr(sep)
        assert not clipped.endswith((" ", ",", ";", ":", "\n", "\t"))
    assert _clip_at_word("short angle", _ALT_ANGLE_MAX_CHARS) == "short angle"
    assert _clip_at_word("x" * 300, _ALT_ANGLE_MAX_CHARS) == "x" * _ALT_ANGLE_MAX_CHARS  # no space: hard cut


def test_k4_prompt_drops_the_headline_naming_requirement_when_the_credit_names_the_topic(tmp_path: Path):
    """K4: the credit line 'Vincent van Gogh, 1889' already shows the 1889 topic, so the prompt asks
    for an editorially strong headline without repeating it; the anti-clickbait rule stays."""
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    fake_client = _FakeGeminiClient(_model_payload("Dark Cypress, Golden Stack", []))
    generate_cover_headline(_sample_topic(), artworks, cover_artwork=cover, allow_gemini=True, client=fake_client)
    prompt = fake_client.models.calls[0]["contents"][0]
    assert "must name the topic subject" not in prompt
    assert "editorially strong" in prompt and "need not repeat" in prompt
    assert "misleading" in prompt and "clickbait" in prompt and "detached from the topic" in prompt


def test_k4_prompt_asks_for_the_topic_when_no_other_cover_field_shows_it(tmp_path: Path):
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    topic = {**_sample_topic(), "topic_id": "religion_x", "title_en": "Daoist Immortals", "category": "religion",
             "selection_criteria": {"search_queries": ["Daoist immortals"]}}
    fake_client = _FakeGeminiClient(_model_payload("Daoist Immortals in Cloud Courts", []))
    generate_cover_headline(topic, artworks, cover_artwork=cover, allow_gemini=True, client=fake_client)
    prompt = fake_client.models.calls[0]["contents"][0]
    assert "nothing else on the cover names the topic" in prompt
    assert "daoist" in prompt.lower() and "immortal" in prompt.lower()


def test_k4_main_headline_stays_default_when_the_credit_line_names_the_topic(tmp_path: Path):
    cover, artworks = _sample_artworks(tmp_path, with_images=True)
    result = generate_cover_headline(
        _sample_topic(), artworks, cover_artwork=cover, allow_gemini=True,
        client=_FakeGeminiClient(_model_payload("Dark Cypress, Golden Stack", ["Two Painters, One Summer of 1889"])),
    )
    assert result["headline_en"] == "Dark Cypress, Golden Stack"
    assert result["default_choice"] == "model_main"
