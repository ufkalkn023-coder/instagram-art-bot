"""Phase 10: hard per-run model budget (call count and worst-case cost) before any paid call."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src import carousel_copy
from src.carousel_copy import build_curatorial_caption_bundle
from src.model_usage import (
    ModelBudget,
    ModelCallGuard,
    estimate_cost_usd,
    input_token_bound,
    use_guard,
)

TOPIC = {
    "topic_id": "compare_the_sea_across_centuries",
    "category": "comparative_art",
    "title_en": "The Sea Across Four Centuries of Painting",
    "title_tr": "Dört Yüzyıllık Resimde Deniz",
    "description_en": "How painters handled open water from the 1600s to the 1900s.",
}
WORKS = [
    {"artist": "Ludolf Bakhuizen", "title": "Ships in a Storm", "year": "1695", "medium": "Oil on canvas", "museum": "Rijksmuseum"},
    {"artist": "Winslow Homer", "title": "Northeaster", "year": "1895", "medium": "Oil on canvas", "museum": "The Met"},
    {"artist": "Claude Monet", "title": "The Sea at Pourville", "year": "1882", "medium": "Oil on canvas", "museum": "NGA"},
]
MODEL_JSON = json.dumps(
    {
        "cover_headline": "Four Centuries of Open Water",
        "opening_hook": "Storm, swell and flat calm: four painters answer the same sea in four centuries.",
        "narrative_paragraph": "Bakhuizen tilts his ships into the wind in 1695, while Homer in 1895 lets one wave fill the canvas.",
        "closing_question": "Which sea would you rather stand beside?",
        "hashtags": ["#seascape", "#arthistory", "#marinepainting"],
        "seo_keywords": ["seascape painting"],
        "caption_tr": "Fırtına, dalga ve durgunluk: dört ressam aynı denize dört yüzyılda cevap veriyor.",
    }
)


class _Client:
    def __init__(self, text: str = MODEL_JSON, *, output_tokens: int = 400) -> None:
        self.calls: list[dict[str, Any]] = []
        self.models = self
        self._text = text
        self._out = output_tokens

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(
            text=self._text,
            usage_metadata=SimpleNamespace(prompt_token_count=1800, candidates_token_count=self._out, thoughts_token_count=0),
        )


def _guard(tmp_path: Path, **budget: Any) -> ModelCallGuard:
    return ModelCallGuard(ModelBudget(ledger_path=tmp_path / "model_usage.jsonl", max_calls_per_package=99, **budget))


def test_caption_model_is_the_supported_flash_lite_and_output_is_capped() -> None:
    assert carousel_copy.CAPTION_GEMINI_MODEL == "gemini-3.5-flash-lite"
    client = _Client()
    build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
    config = client.calls[0]["config"]
    assert client.calls[0]["model"] == "gemini-3.5-flash-lite"
    assert config.max_output_tokens == carousel_copy.CAPTION_MAX_OUTPUT_TOKENS


def test_input_token_bound_is_conservative() -> None:
    # Measured 2026-12-07 with countTokens: ~3 chars per token for JSON/English, 1154 per image.
    assert input_token_bound("x" * 3000) >= 1200
    assert input_token_bound("x" * 3000, images=6) >= 1200 + 6 * 1154


def test_run_call_cap_stops_further_calls(tmp_path: Path) -> None:
    client = _Client()
    guard = _guard(tmp_path, max_calls_per_run=2, run_cost_cap_usd=1.0)
    reasons = []
    with use_guard(guard):
        for _ in range(3):
            guard.start_package()
            reasons.append(build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client).model_fallback_reason)
    assert len(client.calls) == 2
    assert reasons[-1] == "model_run_call_cap"


def test_run_cost_cap_refuses_a_call_whose_worst_case_would_exceed_it(tmp_path: Path) -> None:
    client = _Client()
    bound = input_token_bound("x" * 100)
    worst, _ = estimate_cost_usd("gemini-3.5-flash-lite", bound, carousel_copy.CAPTION_MAX_OUTPUT_TOKENS)
    # A cap below a single call's worst case never lets the call through.
    guard = _guard(tmp_path, run_cost_cap_usd=worst / 2)
    with use_guard(guard):
        result = build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client)
    assert result.model_fallback_reason == "model_run_budget"
    assert client.calls == []


def test_run_spend_counts_actual_cost_then_stops_before_the_cap(tmp_path: Path) -> None:
    client = _Client()
    guard = _guard(tmp_path, run_cost_cap_usd=0.015)
    outcomes = []
    with use_guard(guard):
        for _ in range(10):
            guard.start_package()
            outcomes.append(build_curatorial_caption_bundle(TOPIC, WORKS, allow_gemini=True, client=client).used_gemini)
    assert True in outcomes and outcomes[-1] is False
    assert guard.run_spend_usd() <= 0.015
    worst_rows = [r for r in guard.calls if r["outcome"] != "skipped"]
    assert all(r["worst_case_usd"] >= r["estimated_cost_usd"] for r in worst_rows)


def test_failed_call_without_usage_is_charged_at_its_worst_case(tmp_path: Path) -> None:
    class _Boom(_Client):
        def generate_content(self, **kwargs: Any) -> Any:
            self.calls.append(kwargs)
            raise ValueError("schema mismatch")

    guard = _guard(tmp_path, run_cost_cap_usd=1.0)
    with use_guard(guard), pytest.raises(ValueError):
        from src.model_usage import guarded_call

        with guarded_call("caption", "gemini-3.5-flash-lite", input_tokens=1000, max_output_tokens=1000):
            raise ValueError("schema mismatch")
    worst, _ = estimate_cost_usd("gemini-3.5-flash-lite", 1000, 1000)
    assert guard.run_spend_usd() == pytest.approx(worst)


def test_run_cap_without_a_bound_refuses_instead_of_guessing(tmp_path: Path) -> None:
    from src.model_usage import guarded_call

    guard = _guard(tmp_path, run_cost_cap_usd=1.0)
    with use_guard(guard):
        with guarded_call("caption", "gemini-3.5-flash-lite") as call:
            assert call["skip"] == "model_run_budget_unbounded"


def test_headline_call_is_capped_and_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from src import cover_headline_editor

    # Raised 4096 -> 6144 on 2026-12-09: medium thinking reached the old cap (1914 package).
    assert cover_headline_editor.HEADLINE_MAX_OUTPUT_TOKENS <= 6144
    source = Path(cover_headline_editor.__file__).read_text(encoding="utf-8")
    # Every generate_content call in the headline editor carries the output cap.
    assert source.count("max_output_tokens=HEADLINE_MAX_OUTPUT_TOKENS,") >= source.count("generate_content(")
    assert "input_tokens=input_token_bound(" in source


def test_producer_passes_run_caps_to_its_guard(tmp_path: Path) -> None:
    from src.autonomous_production import AutonomousProducer, ProductionConfig

    config = ProductionConfig(
        production_dir=tmp_path / "production",
        topic_pool=[],
        library_db=None,
        studio_packages_dir=tmp_path / "studio" / "packages",
        run_model_cost_cap_usd=0.25,
        max_model_calls_per_run=12,
    )
    producer = AutonomousProducer(config, service_factory=lambda: None)
    assert (producer.model_guard.budget.run_cost_cap_usd, producer.model_guard.budget.max_calls_per_run) == (0.25, 12)


def test_cli_accepts_run_caps() -> None:
    import scripts.run_production as rp

    source = Path(rp.__file__).read_text(encoding="utf-8")
    assert "--run-cost-cap-usd" in source and "--max-model-calls" in source


# ------------------------------------------------------------------ Phase 10 known-bug sweep
TAPESTRY_TOPIC = {
    "topic_id": "tech_tapestry_weaving_craft",
    "title_en": "Wool, Silk, and Looms: Monumental Narrative Tapestries",
    "category": "artistic_technique",
    "selection_criteria": {"search_queries": ["woven tapestry", "silk wool tapestry"]},
}


def test_silk_painting_support_is_not_tapestry_evidence() -> None:
    from src.curatorial_selector import evaluate_topic_evidence

    scroll = {
        "title": "Snowy Landscape",
        "artist": "Katsushika Hokusai II",
        "medium": "Hanging scroll, ink and color on silk",
        "classification": "Painting",
    }
    tapestry = {
        "title": "The Triumph of Fame",
        "artist": "Unknown",
        "medium": "Tapestry weave; wool and silk",
        "classification": "Textile",
    }
    assert evaluate_topic_evidence(scroll, TAPESTRY_TOPIC).qualified is False
    assert evaluate_topic_evidence(tapestry, TAPESTRY_TOPIC).qualified is True


def test_credit_check_accepts_em_dash_titles_written_without_em_dash() -> None:
    from src.carousel_preflight import _norm

    assert _norm("Nocturne: Blue and Gold—Southampton Water") == _norm("Nocturne: Blue and Gold - Southampton Water")
    assert "—" not in _norm("A—B")


def test_scroll_mount_brocade_and_mummy_textile_are_not_tapestries() -> None:
    from src.curatorial_selector import evaluate_topic_evidence

    puppies = {"title": "Puppies under a Maple Branch", "medium": "ink and pigment on silk mounted on paper and brocade", "classification": "Painting & Drawing"}
    mummy = {"title": "Portrait of a Man Wearing a Laurel Wreath", "medium": "Lime (linden) wood, beeswax, pigments, gold, textile, and natural resin", "classification": "painting"}
    banner = {"title": "Inscribed Banner", "medium": "Silk, metal wrapped thread; lampas", "classification": "Textiles-Woven"}
    assert evaluate_topic_evidence(puppies, TAPESTRY_TOPIC).qualified is False
    assert evaluate_topic_evidence(mummy, TAPESTRY_TOPIC).qualified is False
    textile_topic = {"title_en": "Woven Silk Textiles of Safavid Iran", "category": "artistic_technique", "selection_criteria": {"search_queries": ["silk textile"]}}
    assert evaluate_topic_evidence(banner, TAPESTRY_TOPIC).qualified is False  # lampas, not tapestry
    assert evaluate_topic_evidence(banner, textile_topic).qualified is True


def test_numeric_artist_ids_are_detected() -> None:
    from src.curatorial_selector import has_unresolved_artist_id

    assert has_unresolved_artist_id({"artist": "4486"})
    assert has_unresolved_artist_id({"artist_name": "7053|18143"})
    assert not has_unresolved_artist_id({"artist": "Hokusai"})
    assert not has_unresolved_artist_id({"artist": ""})


def test_tapestry_title_is_not_answered_by_carpets() -> None:
    from src.curatorial_selector import evaluate_topic_evidence

    carpet = {"title": "Ottoman Court Carpet", "medium": "Wool (warp, weft and pile)", "classification": "Textiles-Rugs"}
    tapestry = {"title": "The Hunt", "medium": "Wool and silk; tapestry weave", "classification": "Textiles"}
    assert evaluate_topic_evidence(carpet, TAPESTRY_TOPIC).qualified is False
    assert evaluate_topic_evidence(tapestry, TAPESTRY_TOPIC).qualified is True
    rug_topic = {"title_en": "Prayer Rugs of Anatolia", "category": "artistic_technique", "selection_criteria": {"search_queries": ["prayer rug"]}}
    assert evaluate_topic_evidence(carpet, rug_topic).qualified is True


GRAND_TOUR = {
    "topic_id": "event_grand_tour_italy",
    "title_en": "Postcards of the Grand Tour: Ruins and Skies of Italy",
    "category": "historical_event",
    "description_en": "Eighteenth- and nineteenth-century views of Rome, Venice, and Naples painted for travelers on the Grand Tour.",
    "selection_criteria": {
        "search_queries": ["Venice Grand Canal", "Roman ruins painting", "Naples bay"],
        "year_range": [1720, 1860],
        "required_keywords": ["venice", "rome", "ruins", "naples", "canal", "italy"],
    },
}


def test_title_place_rejects_ruins_from_elsewhere() -> None:
    from src.curatorial_relevance import PRIMARY, REJECTED, assess_artwork_relevance, build_topic_profile

    profile = build_topic_profile(GRAND_TOUR)
    assert "grand" not in profile.anchor_terms  # filler adjective, not a subject
    roman = {"title": "Ruins of the Forum, Rome", "creation_date": "1780", "subjects": ["ruins", "Italy"], "culture": "French"}
    german = {"title": "The Ruin of Kalsmunt near Wetzlar", "creation_date": "1805", "subjects": ["ruins"], "culture": "German"}
    assert assess_artwork_relevance(roman, profile).tier == PRIMARY
    assert assess_artwork_relevance(german, profile).tier == REJECTED


def test_moon_topic_requires_the_moon_not_just_night() -> None:
    from src.curatorial_relevance import PRIMARY, assess_artwork_relevance, build_topic_profile

    topic = {
        "topic_id": "motif_moon_and_nocturnes",
        "title_en": "The Moon as a Lantern in Night Paintings",
        "category": "shared_motif",
        "selection_criteria": {"search_queries": ["moon night", "moonlit landscape", "nocturne"]},
    }
    profile = build_topic_profile(topic)
    watch = {"title": "Officers and other civic guardsmen, known as 'The Night Watch'", "creation_date": "1642", "subjects": ["night"], "medium": "oil on canvas"}
    moon = {"title": "Landscape by Moonlight", "creation_date": "1650", "subjects": ["moon", "night"], "medium": "oil on panel"}
    assert assess_artwork_relevance(watch, profile).tier != PRIMARY
    assert assess_artwork_relevance(moon, profile).tier == PRIMARY


def test_german_attribution_notes_are_translated_in_credits() -> None:
    from src.artwork_metadata import display_artist_name

    # Owner decision K1 (2026-12-09): the museum's "(?)" stays in the credit verbatim.
    assert display_artist_name("Monogrammist AVD oder ADV; möglicherweise Ary de Vois (?)") == (
        "Monogrammist AVD or ADV, possibly Ary de Vois (?)"
    )
    assert display_artist_name("Monogrammist JDC(?)") == "Monogrammist JDC(?)"


def test_long_museum_titles_fit_the_inner_slide_plaque() -> None:
    from PIL import Image

    from src.carousel_design import plaque_title, render_artwork_slide

    hiroshige = (
        'Mitsuke: Ferries Crossing the Tenryu River (Mitsuke, Tenryugawa funawatashi), from the series '
        '"Fifty-three Stations of the Tokaido (Tokaido gojusan tsugi)," also known as the Tokaido with Poem (Kyoka iri Tokaido)'
    )
    assert plaque_title(hiroshige) == "Mitsuke: Ferries Crossing the Tenryu River"
    assert plaque_title("Officers and other civic guardsmen of District II in Amsterdam, under the command of Captain "
                        "Frans Banninck Cocq and Lieutenant Willem van Ruytenburch, known as ‘The Night Watch’") == "The Night Watch"
    assert plaque_title("Portrait of a Woman") == "Portrait of a Woman"
    art = {"title": hiroshige, "artist": "Utagawa Hiroshige", "year": "c. 1840", "medium": "Woodblock print", "museum": "Art Institute of Chicago"}
    slide = render_artwork_slide(art, Image.new("RGB", (900, 600), (90, 120, 150)), palette="warm_ivory", slide_style="artfolio_gallery")
    assert slide.size == (1080, 1350)


def test_nationality_in_a_movement_title_rejects_other_schools() -> None:
    from src.curatorial_relevance import PRIMARY, REJECTED, assess_artwork_relevance, build_topic_profile

    topic = {
        "topic_id": "movement_russian_avant_garde_prints",
        "title_en": "Bold Forms of Early Russian Modernism",
        "category": "art_movement",
        "selection_criteria": {"search_queries": ["Natalia Goncharova", "Mikhail Larionov", "Wassily Kandinsky"]},
    }
    profile = build_topic_profile(topic)
    homer = {"title": "The Herring Net", "creation_date": "1885", "subjects": ["modernism"], "culture": "American"}
    russian = {"title": "Composition", "creation_date": "1913", "subjects": ["modernism"], "culture": "Russian"}
    assert assess_artwork_relevance(homer, profile).tier == REJECTED
    assert assess_artwork_relevance(russian, profile).tier == PRIMARY


def test_cover_credit_keeps_date_ranges_and_the_uncertainty_mark() -> None:
    from src.cover_lab.creative_director import cover_credit_line

    assert cover_credit_line("Peter Paul Rubens", "1633–34") == "Peter Paul Rubens, 1633-34"
    assert cover_credit_line("Gerrit Dou", "c. 1631 - c. 1632") == "Gerrit Dou, c. 1631-c. 1632"
    # Owner decision K1 (2026-12-09) overrides the Phase 10 rule that dropped "(?)".
    assert cover_credit_line("Monogrammist JDC(?)", "1749-1848") == "Monogrammist JDC(?), 1749-1848"
