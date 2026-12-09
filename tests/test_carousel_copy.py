"""Tests for bounded English copy, zero em-dash, de-slop, and opt-in Gemini."""

from __future__ import annotations

import builtins
import json
import re
import sys
from types import SimpleNamespace

import pytest

from src.carousel_caption import format_carousel_caption
from src.carousel_copy import (
    CarouselCopyBundle,
    CuratorialCaptionResult,
    build_carousel_copy_bundle,
    build_curatorial_caption_bundle,
    find_em_dash_or_slop_violations,
    is_mechanical_catalogue_caption,
    validate_editorial_copy,
)


def _sample_artworks(count: int = 3) -> list[dict[str, object]]:
    items = [
        {
            "id": "art_1",
            "artist": "Vilhelm Hammershoi",
            "title": "Interior in Strandgade",
            "year": "1901",
            "medium": "Oil on canvas",
            "museum": "Art Institute of Chicago",
            "description": "Sunlight falls across an empty Copenhagen room in muted gray and cream tones.",
        },
        {
            "id": "art_2",
            "artist": "Edward Hopper",
            "title": "Nighthawks",
            "year": "1942",
            "medium": "Oil on canvas",
            "museum": "Art Institute of Chicago",
            "description": "Late-night figures sit behind the curved glass of an urban diner.",
        },
        {
            "id": "art_3",
            "artist": "Johannes Vermeer",
            "title": "Woman in Blue Reading a Letter",
            "year": "c. 1663",
            "medium": "Oil on canvas",
            "museum": "Rijksmuseum",
            "description": "A woman stands near a window reading a letter in cool daylight.",
        },
    ]
    if count <= len(items):
        return items[:count]
    extra = [
        {
            "id": f"art_{index}",
            "artist": f"Artist {index}",
            "title": f"Quiet Study {index}",
            "year": str(1850 + index),
            "medium": "Oil on canvas",
            "museum": "Metropolitan Museum of Art",
            "description": f"An interior painting study number {index} with calm daylight.",
        }
        for index in range(len(items) + 1, count + 1)
    ]
    return items + extra


def _valid_bundle(**overrides: object) -> CarouselCopyBundle:
    defaults: dict[str, object] = {
        "cover_headline": "Quiet Light in Painted Rooms",
        "opening_hook": "Three museum paintings built around stillness and window light.",
        "narrative_paragraph": (
            "Across these three works from the Art Institute of Chicago and the Rijksmuseum, "
            "each painter uses quiet architecture and directional daylight to hold attention "
            "without theatrical gesture."
        ),
        "closing_question": "Which room holds your attention longest?",
        "hashtags": ["#ArtHistory", "#MuseumArt", "#OilPainting", "#Artfolio"],
        "seo_keywords": ["museum painting", "interior light", "oil on canvas"],
    }
    defaults.update(overrides)
    return CarouselCopyBundle(**defaults)


@pytest.mark.parametrize(
    "bad_text",
    [
        "Quiet light \u2014 painted with restraint.",
        "A display of timeless beauty across three galleries.",
        "This visual symphony connects three interior scenes.",
        "Let us delve into these three oil paintings.",
        "A rich tapestry of muted tones and daylight.",
        "The tapestry of light across painted rooms.",
        "A breathtaking masterpiece from the gallery.",
        "This scene invites the viewer into quiet stillness.",
        "Stop scrolling and look at these three rooms.",
        "Quiet light\u200b painted on canvas.",
    ],
)
def test_rejects_em_dash_and_ai_slop_phrases(bad_text: str):
    artworks = _sample_artworks(3)
    direct_violations = find_em_dash_or_slop_violations(bad_text)
    assert direct_violations, f"Expected violation for: {bad_text!r}"

    bundle = _valid_bundle(narrative_paragraph=bad_text)
    violations = validate_editorial_copy(bundle, artworks)
    assert violations, f"Expected bundle violation for: {bad_text!r}"


@pytest.mark.parametrize(
    ("headline", "should_pass"),
    [
        ("Light", False),
        ("Quiet Light", False),
        ("Quiet Painted Rooms", True),
        ("Quiet Light in Painted Rooms", True),
        ("Quiet Light Inside Three Painted Rooms", True),
        ("Quiet Light Inside Three Very Old Painted Rooms", False),
        ("One Two Three Four Five Six Seven Eight Nine Ten", False),
    ],
)
def test_cover_headline_enforces_3_to_6_words(headline: str, should_pass: bool):
    artworks = _sample_artworks(3)
    bundle = _valid_bundle(cover_headline=headline)
    violations = validate_editorial_copy(bundle, artworks)
    if should_pass:
        assert violations == []
    else:
        assert "cover_headline_word_count_out_of_range" in violations


def test_hashtags_bounded_3_to_5_and_caption_under_2200_chars():
    artworks = _sample_artworks(3)

    too_few = _valid_bundle(hashtags=["#ArtHistory", "#MuseumArt"])
    assert "hashtags_count_out_of_range" in validate_editorial_copy(too_few, artworks)

    too_many = _valid_bundle(
        hashtags=[
            "#ArtHistory",
            "#MuseumArt",
            "#OilPainting",
            "#FineArt",
            "#Artfolio",
            "#ExtraTag",
        ]
    )
    assert "hashtags_count_out_of_range" in validate_editorial_copy(too_many, artworks)

    valid = _valid_bundle()
    assert validate_editorial_copy(valid, artworks) == []

    caption = format_carousel_caption(valid, artworks)
    assert len(caption) <= 2200
    assert "\u2014" not in caption

    expected_lines = [
        "1. Vilhelm Hammershoi, Interior in Strandgade, 1901, Oil on canvas, Art Institute of Chicago",
        "2. Edward Hopper, Nighthawks, 1942, Oil on canvas, Art Institute of Chicago",
        "3. Johannes Vermeer, Woman in Blue Reading a Letter, c. 1663, Oil on canvas, Rijksmuseum",
    ]
    positions = [caption.index(line) for line in expected_lines]
    assert positions == sorted(positions)
    assert "#ArtHistory #MuseumArt #OilPainting #Artfolio" in caption


def test_gemini_never_called_without_explicit_opt_in(monkeypatch: pytest.MonkeyPatch):
    artworks = _sample_artworks(3)
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "google" or name.startswith("google.genai") or name == "src.gemini_ai":
            raise AssertionError(f"Unexpected Gemini import when allow_gemini=False: {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.delitem(sys.modules, "google.genai", raising=False)

    class ForbiddenClient:
        def __getattr__(self, item: str):
            raise AssertionError(f"Gemini client touched when allow_gemini=False: {item}")

    bundle = build_carousel_copy_bundle(
        artworks,
        theme_title="Quiet Interior Light",
        allow_gemini=False,
        gemini_client=ForbiddenClient(),
    )
    assert isinstance(bundle, CarouselCopyBundle)
    assert validate_editorial_copy(bundle, artworks) == []

    caption = format_carousel_caption(bundle, artworks)
    assert len(caption) <= 2200
    assert "\u2014" not in caption


def test_ungrounded_year_claim_rejected():
    artworks = _sample_artworks(3)
    bundle = _valid_bundle(
        narrative_paragraph="Painted in 1789, these rooms study calm daylight on canvas."
    )
    violations = validate_editorial_copy(bundle, artworks)
    assert "ungrounded_year_claim" in violations


def test_closing_question_optional_none_is_valid():
    artworks = _sample_artworks(3)
    bundle = _valid_bundle(closing_question=None)
    assert validate_editorial_copy(bundle, artworks) == []
    caption = format_carousel_caption(bundle, artworks)
    assert "?" not in caption
    assert len(caption) <= 2200


def test_non_english_editorial_copy_rejected():
    artworks = _sample_artworks(3)
    bundle = _valid_bundle(
        narrative_paragraph="Bu tablolar bir oda ve pencere ile sessiz bir kompozisyon sunar."
    )
    violations = validate_editorial_copy(bundle, artworks)
    assert "non_english_copy" in violations


def test_deterministic_bundle_and_hashtags_screen_slop_words_from_medium_and_theme():
    artworks = _sample_artworks(3)
    for art in artworks:
        art["medium"] = "Tapestry"
        art["museum"] = "Tapestry Museum"

    bundle = build_carousel_copy_bundle(
        artworks,
        theme_title="Tapestry",
        allow_gemini=False,
    )
    assert validate_editorial_copy(bundle, artworks) == []
    assert all(not find_em_dash_or_slop_violations(tag) for tag in bundle.hashtags)
    assert len(bundle.hashtags) >= 3


def test_gemini_opt_in_accepts_valid_json_and_falls_back_on_slop_or_invalid_json():
    import json
    from types import SimpleNamespace

    artworks = _sample_artworks(3)

    class StubClient:
        def __init__(self, text: str):
            self._text = text
            self.calls: list[dict] = []
            self.models = SimpleNamespace(generate_content=self._generate)

        def _generate(self, *, model: str, contents: str, config=None):
            self.calls.append({"model": model, "contents": contents})
            return SimpleNamespace(text=self._text)

    valid_payload = {
        "cover_headline": "Window Light in Painted Rooms",
        "opening_hook": "Three museum paintings shaped by quiet window light.",
        "narrative_paragraph": (
            "Across Chicago and Amsterdam, these painters use stillness and framed daylight "
            "to anchor each room without theatrical gesture."
        ),
        "closing_question": "Which interior holds your eye longest?",
        "hashtags": ["#ArtHistory", "#MuseumArt", "#OilPainting", "#Artfolio"],
        "seo_keywords": ["interior light", "oil on canvas", "museum collection"],
    }
    valid_client = StubClient(json.dumps(valid_payload))
    accepted = build_carousel_copy_bundle(
        artworks,
        theme_title="Quiet Interior Light",
        allow_gemini=True,
        gemini_client=valid_client,
    )
    assert len(valid_client.calls) == 1
    assert accepted.cover_headline == "Window Light in Painted Rooms"
    assert validate_editorial_copy(accepted, artworks) == []

    slop_payload = {
        **valid_payload,
        "narrative_paragraph": "A breathtaking tapestry of timeless beauty across rooms.",
    }
    slop_client = StubClient(json.dumps(slop_payload))
    slop_fallback = build_carousel_copy_bundle(
        artworks,
        theme_title="Quiet Interior Light",
        allow_gemini=True,
        gemini_client=slop_client,
    )
    assert len(slop_client.calls) == 1
    assert slop_fallback.cover_headline != "Window Light in Painted Rooms"
    assert validate_editorial_copy(slop_fallback, artworks) == []

    invalid_client = StubClient("not-valid-json {{{")
    invalid_fallback = build_carousel_copy_bundle(
        artworks,
        theme_title="Quiet Interior Light",
        allow_gemini=True,
        gemini_client=invalid_client,
    )
    assert len(invalid_client.calls) == 1
    assert validate_editorial_copy(invalid_fallback, artworks) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4 museum works brought together across 2 collections.", True),
        (
            "Drawn from Metropolitan Museum of Art, these 4 works compare how artists handle light, framing, and surface.",
            True,
        ),
        ("A collection of artworks from European museums.", True),
        ("Here are 5 paintings from the 19th century.", True),
        ("One calendar year, 1889, seen through 3 dated museum works.", False),
        ("Claude Monet, read closely through 4 public-domain works.", False),
    ],
)
def test_is_mechanical_catalogue_caption(text: str, expected: bool):
    assert is_mechanical_catalogue_caption(text) is expected


def test_curatorial_caption_bundle_varied_category_openings_and_bilingual_output():
    artworks = [
        {
            "canonical_id": "met_1",
            "artist_name": "Claude Monet",
            "title": "Bridge over a Pond of Water Lilies",
            "creation_date": "1899",
            "medium": "Oil on canvas",
            "museum_name": "Metropolitan Museum of Art",
            "inclusion_reason_en": "Dated precisely to 1899. Verified work by Claude Monet.",
            "inclusion_reason_tr": "Kesin olarak 1899 yilina tarihleniyor. Claude Monet eseri.",
        },
        {
            "canonical_id": "aic_2",
            "artist_name": "Camille Pissarro",
            "title": "The Place du Havre, Paris",
            "creation_date": "1899",
            "medium": "Oil on canvas",
            "museum_name": "Art Institute of Chicago",
            "inclusion_reason_en": "Dated precisely to 1899. Street light study.",
            "inclusion_reason_tr": "Kesin olarak 1899 yilina tarihleniyor. Sokak isigi calismasi.",
        },
        {
            "canonical_id": "cma_3",
            "artist_name": "Vilhelm Hammershoi",
            "title": "Interior with Sunlight on the Floor",
            "creation_date": "1899",
            "medium": "Oil on canvas",
            "museum_name": "Cleveland Museum of Art",
            "inclusion_reason_en": "Dated precisely to 1899. Quiet architectural daylight.",
            "inclusion_reason_tr": "Kesin olarak 1899 yilina tarihleniyor. Sessiz mekan isigi.",
        },
    ]

    topics = [
        {
            "topic_id": "year_1899",
            "category": "specific_year",
            "format_type": "C",
            "title_en": "What Artists Painted in 1899",
            "title_tr": "1899 Yilinda Ressamlar Neler Resmetti",
            "description_en": "A verified snapshot of museum paintings dated precisely to 1899.",
            "description_tr": "Kesin olarak 1899 yilina tarihlenen muze eserleri.",
            "selection_criteria": {"exact_year": 1899},
        },
        {
            "topic_id": "monet_focus",
            "category": "artist_focus",
            "format_type": "B",
            "title_en": "Key Works by Claude Monet",
            "title_tr": "Claude Monet Eserlerinden Secmeler",
            "description_en": "A focused look at Claude Monet across public-domain collections.",
            "description_tr": "Kamu mali koleksiyonlardan Claude Monet seckisi.",
            "selection_criteria": {"artist": "Claude Monet"},
        },
        {
            "topic_id": "quiet_solitude",
            "category": "emotion_human",
            "format_type": "E",
            "title_en": "Quiet Solitude in Painted Rooms",
            "title_tr": "Resmedilmis Odalarda Sessiz Yalnizlik",
            "description_en": "Stillness and posture carried through subtle gestures in paint.",
            "description_tr": "Resimde kucuk jestlerle tasinan sessizlik ve yalnizlik.",
            "selection_criteria": {"required_keywords": ["interior"]},
        },
        {
            "topic_id": "light_compare",
            "category": "comparative_art",
            "format_type": "D",
            "title_en": "Two Approaches to Late Daylight",
            "title_tr": "Gec Gun Isigina Iki Farkli Yaklasim",
            "description_en": "Side-by-side contrasts in how painters build atmosphere.",
            "description_tr": "Ressamlarin atmosfer kurma bicimlerinin karsilastirmasi.",
            "selection_criteria": {"required_keywords": ["light"]},
        },
    ]

    opening_hooks: list[str] = []
    results_by_cat: dict[str, CuratorialCaptionResult] = {}

    for topic in topics:
        res = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
        assert isinstance(res, CuratorialCaptionResult)
        assert res.used_gemini is False
        assert res.title_en == topic["title_en"]
        assert res.title_tr == topic["title_tr"]
        assert res.caption_en.strip()
        assert res.caption_tr.strip()
        assert "\u2014" not in res.caption_en
        assert "\u2014" not in res.caption_tr
        assert len(res.caption_en) <= 2200
        assert not is_mechanical_catalogue_caption(res.caption_en)
        assert "1. Claude Monet, Bridge over a Pond of Water Lilies, 1899, Oil on canvas, Metropolitan Museum of Art" in res.caption_en
        assert "3. Vilhelm Hammershoi, Interior with Sunlight on the Floor, 1899, Oil on canvas, Cleveland Museum of Art" in res.caption_en
        assert "Eser Künyeleri:" in res.caption_tr
        assert 3 <= len(res.bundle.hashtags) <= 5
        opening_hooks.append(res.bundle.opening_hook)
        results_by_cat[str(topic["category"])] = res

    # Distinct opening hooks across different editorial families
    assert len(set(opening_hooks)) == len(topics)
    # Closing question is natural/optional, not forced on every post
    assert results_by_cat["specific_year"].bundle.closing_question is None
    assert results_by_cat["artist_focus"].bundle.closing_question is None
    assert results_by_cat["emotion_human"].bundle.closing_question is not None
    assert results_by_cat["comparative_art"].bundle.closing_question is not None


def test_curatorial_caption_bundle_never_calls_gemini_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
):
    artworks = _sample_artworks(3)
    topic = {
        "topic_id": "window_light",
        "category": "atmosphere_aesthetic",
        "format_type": "H",
        "title_en": "Quiet Figures Beside Open Windows",
        "title_tr": "Acik Pencerelerin Yanindaki Sessiz Figurler",
        "description_en": "Daylight entering quiet rooms across three museum collections.",
        "description_tr": "Uc muze koleksiyonunda sessiz odalara giren gun isigi.",
    }
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "google" or name.startswith("google.genai") or name == "src.gemini_ai":
            raise AssertionError(f"Unexpected Gemini import when allow_gemini=False: {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.delitem(sys.modules, "google.genai", raising=False)

    class ForbiddenClient:
        def __getattr__(self, item: str):
            raise AssertionError(f"Gemini client touched when allow_gemini=False: {item}")

    res = build_curatorial_caption_bundle(
        topic,
        artworks,
        allow_gemini=False,
        client=ForbiddenClient(),
    )
    assert res.used_gemini is False
    assert not is_mechanical_catalogue_caption(res.caption_en)
    assert "\u2014" not in res.caption_en
    assert res.caption_tr.strip()


def test_curatorial_caption_uses_grounded_cover_story_with_existing_api_key(monkeypatch):
    from src import gemini_ai

    story = {
        "status": "grounded",
        "headline_en": "Sunlight Across an Empty Room",
        "grounding": {
            "evidence_summary": "A bright patch of sunlight falls across Hammershoi's empty room.",
            "payoff_artworks": [{"artwork_id": "art_1", "slide_number": 2}],
        },
    }

    class CaptionClient:
        def __enter__(self):
            return SimpleNamespace(models=self)

        def __exit__(self, *args):
            pass

        def generate_content(self, *, model, contents, config=None):
            assert model == "gemini-3.5-flash-lite"
            payload = json.loads(contents.split("\nInput: ", 1)[1])
            assert payload["cover_story"] == {
                "headline": story["headline_en"],
                "evidence": story["grounding"],
            }
            return SimpleNamespace(text=json.dumps({
                "cover_headline": story["headline_en"],
                "opening_hook": "Follow the patch of sunlight across the empty room.",
                "narrative_paragraph": "Hammershoi leaves the room empty and lets daylight pick out the bare wall.",
                "hashtags": ["#hammershoi", "#arthistory", "#interiorpaintings"],
                "caption_tr": "Hammershoi, boş odanın duvarını gün ışığıyla aydınlatıyor.",
            }))

    def create_client(key):
        assert key == "test-key"
        return CaptionClient()

    monkeypatch.setenv("GOOGLE_GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini_ai, "_create_client", create_client)
    result = build_curatorial_caption_bundle(
        {"title_en": story["headline_en"]},
        _sample_artworks(),
        allow_gemini=True,
        headline_editor=story,
    )

    assert result.used_gemini
    assert result.caption_en.startswith("Follow the patch of sunlight")


def test_gemini_copy_failure_falls_back_but_leaves_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """A broken Gemini path must stay visible in logs, not silently become template copy."""
    import src.carousel_copy as carousel_copy

    def boom(*_args, **_kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(carousel_copy, "_generate_bundle_with_gemini", boom)
    artworks = _sample_artworks(3)
    with caplog.at_level("WARNING", logger="src.carousel_copy"):
        bundle = build_carousel_copy_bundle(
            artworks, theme_title="Quiet Interior Light", allow_gemini=True, gemini_client=object()
        )
    assert validate_editorial_copy(bundle, artworks) == []
    assert any(
        "carousel_copy_gemini_fallback" in r.getMessage() and "RuntimeError" in r.getMessage()
        for r in caplog.records
    )
    assert all("provider down" not in r.getMessage() for r in caplog.records)


def test_gemini_curatorial_caption_failure_falls_back_but_leaves_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    import src.carousel_copy as carousel_copy

    def boom(*_args, **_kwargs):
        raise TimeoutError("slow")

    monkeypatch.setattr(carousel_copy, "_generate_curatorial_caption_with_gemini", boom)
    topic = {
        "topic_id": "window_light",
        "category": "atmosphere_aesthetic",
        "format_type": "H",
        "title_en": "Quiet Figures Beside Open Windows",
        "title_tr": "Acik Pencerelerin Yanindaki Sessiz Figurler",
        "description_en": "Daylight entering quiet rooms across three museum collections.",
        "description_tr": "Uc muze koleksiyonunda sessiz odalara giren gun isigi.",
    }
    with caplog.at_level("WARNING", logger="src.carousel_copy"):
        res = build_curatorial_caption_bundle(topic, _sample_artworks(3), allow_gemini=True, client=object())
    assert res.used_gemini is False
    assert any(
        "curatorial_caption_gemini_fallback" in r.getMessage() and "TimeoutError" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        # Titles that fit the printed-cover limits (8 words, 72 chars) are kept whole,
        # punctuation included: shortening them only to hit a word count lost the subject
        # ("Doorways Light and Quiet Shock" dropped "The Annunciation").
        ("How Claude Monet Painted Moving Water and Light", "How Claude Monet Painted Moving Water and Light"),
        ("Chiaroscuro: How Artists Sculpted Form Out of Darkness", "Chiaroscuro: How Artists Sculpted Form Out of Darkness"),
        ("Song Dynasty Quiet Ink Landscapes (960-1279)", "Song Dynasty Quiet Ink Landscapes"),
        ("The Annunciation: Doorways, Light, and Quiet Shock", "The Annunciation: Doorways, Light, and Quiet Shock"),
        ("Mary Magdalene: Contemplation by Candlelight", "Mary Magdalene: Contemplation by Candlelight"),
        ("How Different Cultures Painted the Same Subject: Flowers", "How Different Cultures Painted the Same Subject: Flowers"),
        ("Early Netherlandish Detail (1420-1500)", "Early Netherlandish Detail, 1420-1500"),
        ("Skulls, Blooms, and the Brevity of Life", "Skulls, Blooms, and the Brevity of Life"),
        # Genuinely long titles: keep "Subject: short subtitle", else cut at a phrase boundary.
        (
            "Chiaroscuro: How Northern and Southern Artists Sculpted Form Out of Pure Darkness",
            "Chiaroscuro: How Northern and Southern Artists Sculpted Form",
        ),
        (
            "Why 17th-Century Painters Used a Single Candle to Stage Solitude and Quiet Night",
            "Why 17th-Century Painters Used a Single Candle",
        ),
    ],
)
def test_long_topic_titles_are_shortened_at_phrase_boundaries(title: str, expected: str) -> None:
    from src.carousel_copy import _sanitize_headline_words

    assert _sanitize_headline_words(title) == expected


def test_deterministic_turkish_caption_keeps_selection_reasons_out():
    """The Turkish control caption must not carry internal selection notes (caption fact check leak)."""
    from src.caption_fact_check import check_caption_facts

    artworks = [
        {
            "canonical_id": f"nga_{idx}",
            "artist_name": artist,
            "title": title,
            "creation_date": "c. 1868",
            "medium": "Oil on wood",
            "museum_name": "National Gallery of Art",
            "inclusion_reason_en": "Primary subject: 'hands' in title.",
            "inclusion_reason_tr": "c. 1868 tarihli. Birincil özne: 'hands' in eser adı; year_range:1850-1880 koşulu sağlanıyor.",
        }
        for idx, (artist, title) in enumerate(
            [("Camille Corot", "Woman with a Mandolin in her Hand"), ("Edgar Degas", "Hands of a Dancer"),
             ("Gustave Courbet", "Hand Study")],
            start=1,
        )
    ]
    topic = {
        "topic_id": "hands",
        "category": "philosophy_ideas",
        "format_type": "E",
        "title_en": "The Rhetoric of Hands",
        "title_tr": "Ellerin Retoriği",
        "description_en": "Gesture as speech in painted hands.",
        "description_tr": "Resmedilmiş ellerde konuşma olarak jest.",
        "selection_criteria": {"required_keywords": ["hand"]},
    }
    result = build_curatorial_caption_bundle(topic, artworks, allow_gemini=False)
    assert "Birincil özne" not in result.caption_tr
    assert "Küratöryel bağlam notu" not in result.caption_tr
    report = check_caption_facts({"caption": result.caption_en, "caption_tr": result.caption_tr, "artworks": artworks})
    assert [f for f in report.to_dict()["errors"] if f["code"] == "leak"] == []


def _capture_caption_prompt(monkeypatch, artworks):
    from src import gemini_ai

    seen: dict[str, str] = {}

    class CaptionClient:
        def __enter__(self):
            return SimpleNamespace(models=self)

        def __exit__(self, *args):
            pass

        def generate_content(self, *, model, contents, config=None):
            seen["prompt"] = contents
            return SimpleNamespace(text="{}")

    monkeypatch.setenv("GOOGLE_GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini_ai, "_create_client", lambda key: CaptionClient())
    build_curatorial_caption_bundle({"title_en": "Quiet Rooms"}, artworks, allow_gemini=True)
    return seen.get("prompt", "")


def test_caption_prompt_asks_to_state_an_uncertain_attribution_in_words(monkeypatch):
    """Owner decision K1 (2026-12-09): "(?)" stays in credits; prose says it in words."""
    artworks = _sample_artworks()
    artworks[0] = {**artworks[0], "artist": "Monogrammist JDC(?)"}
    prompt = _capture_caption_prompt(monkeypatch, artworks)
    assert "attributed to" in prompt and "(?)" in prompt


def test_caption_prompt_has_no_attribution_note_without_an_uncertain_artist(monkeypatch):
    prompt = _capture_caption_prompt(monkeypatch, _sample_artworks())
    assert "the attribution remains uncertain" not in prompt


def test_caption_prompt_lists_the_banned_cliche_terms(monkeypatch):
    """Launch prep 2026-12-09: 11 of 25 stock captions were rejected for words such as
    'meticulous', 'profound', 'journey' and 'harness' that the prompt never named."""
    from src.carousel_copy import _load_slop_rules

    prompt = _capture_caption_prompt(monkeypatch, _sample_artworks())
    for term in ("meticulous", "profound", "utilizing", "masterpiece"):
        assert term in prompt
    # K5 (PREF-021): literal-use words such as "harness" and "realm" are no longer banned.
    banned_segment = prompt.split("rejects the whole caption):", 1)[1].split(". ", 1)[0]
    assert "harness" not in banned_segment.split(", ") and "realm" not in banned_segment.split(", ")
    single_word_terms = [t for t, _ in _load_slop_rules()[0] if " " not in t]
    assert all(term in prompt for term in single_word_terms)


_RETRY_VALID = {
    "cover_headline": "Window Light in Painted Rooms",
    "opening_hook": "Three museum paintings shaped by quiet window light.",
    "narrative_paragraph": (
        "Across Chicago and Amsterdam, these painters use stillness and framed daylight "
        "to anchor each room without theatrical gesture."
    ),
    "closing_question": "Which interior holds your eye longest?",
    "hashtags": ["#ArtHistory", "#MuseumArt", "#OilPainting", "#Artfolio"],
    "seo_keywords": ["interior light", "oil on canvas", "museum collection"],
    "caption_tr": "Pencere isigiyla sekillenen uc muze resmi.",
}


class _SequenceCaptionClient:
    def __init__(self, payloads):
        self._payloads = list(payloads)
        self.prompts: list[str] = []
        self.models = self

    def generate_content(self, *, model, contents, config=None):
        self.prompts.append(contents)
        return SimpleNamespace(text=json.dumps(self._payloads.pop(0)))


def test_rejected_caption_is_retried_once_with_the_violated_rules_named():
    """Follow-up 2026-12-09: one retry that tells the model which rule and term failed."""
    bad = {**_RETRY_VALID,
           "narrative_paragraph": _RETRY_VALID["narrative_paragraph"].replace("stillness", "meticulous stillness"),
           "hashtags": ["#ArtHistory", "#1884Art", "#OilPainting"]}
    client = _SequenceCaptionClient([bad, _RETRY_VALID])
    result = build_curatorial_caption_bundle({"title_en": "Quiet Rooms"}, _sample_artworks(), allow_gemini=True,
                                             client=client)
    assert result.used_gemini and result.bundle.cover_headline == "Window Light in Painted Rooms"
    assert len(client.prompts) == 2
    feedback = client.prompts[1][len(client.prompts[0]):]
    assert '"meticulous"' in feedback and "#1884Art" in feedback


def test_caption_retry_happens_at_most_once():
    bad = {**_RETRY_VALID, "narrative_paragraph": "A profound and meticulous study of rooms in daylight."}
    client = _SequenceCaptionClient([bad, bad, bad])
    result = build_curatorial_caption_bundle({"title_en": "Quiet Rooms"}, _sample_artworks(), allow_gemini=True,
                                             client=client)
    assert len(client.prompts) == 2
    assert not result.used_gemini and result.model_fallback_reason == "model_output_rejected"


def test_unparseable_caption_output_is_not_retried():
    client = SimpleNamespace(prompts=[])

    def generate_content(*, model, contents, config=None):
        client.prompts.append(contents)
        return SimpleNamespace(text="not json")

    client.models = SimpleNamespace(generate_content=generate_content)
    result = build_curatorial_caption_bundle({"title_en": "Quiet Rooms"}, _sample_artworks(), allow_gemini=True,
                                             client=client)
    assert len(client.prompts) == 1 and not result.used_gemini


def test_caption_retry_has_its_own_allowance_under_the_package_cap(tmp_path):
    """A draft already spends its 2 calls (headline + caption); the retry gets one extra
    caption_retry call, nothing else does, and money caps still apply."""
    from src.model_usage import ModelBudget, ModelCallGuard, guarded_call, use_guard

    guard = ModelCallGuard(ModelBudget(max_calls_per_package=2, ledger_path=tmp_path / "usage.jsonl"))
    bad = {**_RETRY_VALID, "narrative_paragraph": "A meticulous study of rooms in daylight."}
    client = _SequenceCaptionClient([bad, _RETRY_VALID])
    with use_guard(guard):
        guard.start_package()
        with guarded_call("headline", "gemini-4-hydrogen") as call:
            assert call["skip"] is None
        result = build_curatorial_caption_bundle({"title_en": "Quiet Rooms"}, _sample_artworks(),
                                                 allow_gemini=True, client=client)
        assert result.used_gemini
        with guarded_call("caption_retry", "gemini-3.5-flash-lite") as call:
            assert call["skip"] == "model_call_limit"
        with guarded_call("caption", "gemini-3.5-flash-lite") as call:
            assert call["skip"] == "model_call_limit"
    purposes = [json.loads(line)["purpose"] for line in (tmp_path / "usage.jsonl").read_text().splitlines()]
    assert purposes[:3] == ["headline", "caption", "caption_retry"]


def test_caption_prompt_forbids_hashtags_that_start_with_a_digit(monkeypatch):
    """Stock 2026-12-09: '#1884Art' failed _SINGLE_HASHTAG_RE and the 1884 caption fell to template."""
    prompt = _capture_caption_prompt(monkeypatch, _sample_artworks())
    assert "no years, numbers or leading digits" in prompt
    # A year example made the model copy it (#Art1762, #Painting1865 in the follow-up run).
    assert not re.search(r"#[A-Za-z]*\d", prompt.split("Input:")[0])
