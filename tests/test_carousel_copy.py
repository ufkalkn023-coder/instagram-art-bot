"""Tests for bounded English copy, zero em-dash, de-slop, and opt-in Gemini."""

from __future__ import annotations

import builtins
import sys

import pytest

from src.carousel_caption import format_carousel_caption
from src.carousel_copy import (
    CarouselCopyBundle,
    build_carousel_copy_bundle,
    find_em_dash_or_slop_violations,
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

        def _generate(self, *, model: str, contents: str):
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
