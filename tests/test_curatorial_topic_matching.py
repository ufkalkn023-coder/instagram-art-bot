"""Regression tests for topic-evidence vs weak-word matching in curatorial selection."""

from __future__ import annotations

from src.curatorial_selector import (
    evaluate_topic_evidence,
    select_artworks_for_topic,
)


def _work(
    cid: str,
    *,
    title: str,
    artist: str = "Unknown Artist",
    date: str = "1670",
    source: str = "rijksmuseum",
    museum: str = "Rijksmuseum",
    medium: str = "oil on canvas",
    classification: str = "Painting",
    culture: str = "Dutch",
    description: str = "",
    subjects: list[str] | None = None,
    tags: list[str] | None = None,
    quality_score: float = 95.0,
) -> dict:
    return {
        "canonical_id": cid,
        "source": source,
        "source_id": cid.split("_", 1)[-1],
        "title": title,
        "artist_name": artist,
        "creation_date": date,
        "medium": medium,
        "classification": classification,
        "culture": culture,
        "museum_name": museum,
        "is_public_domain": True,
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "description": description,
        "subjects": subjects or [],
        "tags": tags or [],
        "image_url": f"https://example.org/{cid}.jpg",
        "image_width": 1600,
        "image_height": 1200,
        "quality_score": quality_score,
    }


def _winter_topic() -> dict:
    return {
        "topic_id": "atmosphere_winter_snow_silence",
        "title_en": "The Strange Silence of Snow in Landscape Painting",
        "category": "atmosphere_aesthetic",
        "format_type": "H",
        "description_en": "Snow-covered villages, frozen canals, and pale winter skies capturing cold air with crisp restraint.",
        "selection_criteria": {
            "search_queries": ["winter snow painting", "frozen canal"],
            "required_keywords": ["snow", "winter", "ice", "frost", "frozen"],
            "min_works": 4,
            "target_works": 6,
        },
    }


def _porcelain_cross_topic() -> dict:
    return {
        "topic_id": "cross_blue_and_white_porcelain",
        "title_en": "Blue and White Porcelain Traveling From China to Dutch Tables",
        "category": "cross_cultural_dialogue",
        "format_type": "D",
        "description_en": "Trace how Ming and Qing porcelain inspired Dutch still lifes and Delftware across global sea routes.",
        "selection_criteria": {
            "search_queries": ["porcelain still life", "Chinese blue white porcelain"],
            "required_keywords": ["porcelain", "ceramic", "bowl", "vase", "chinese", "dutch"],
            "min_works": 4,
            "target_works": 6,
        },
    }


def test_winter_topic_rejects_surname_and_companion_mentions_but_keeps_true_winter_works() -> None:
    topic = _winter_topic()
    candidates = [
        _work(
            "rijksmuseum_SK-A-4836",
            title="Portrait of Esther Winter, Wife of Balthasar Denner",
            artist="Balthasar Denner",
            date="1738",
            medium="miniatuur op ivoor",
            culture="",
            description="Balthasar Denner (1685 - 1749). Esther Winter, wife of Balthasar Denner. Ivory, 1738.",
            subjects=["Balthasar Denner (1685 - 1749). Esther Winter, wife of Balthasar Denner. Ivory, 1738."],
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-3232",
            title="The Autumn",
            artist="Jacob de Wit",
            date="1747",
            description="This overdoor, like Winter and Summer elsewhere in this gallery, came from the house of Cornelis Hop.",
            subjects=["This overdoor, like Winter and Summer elsewhere in this gallery, came from the house of Cornelis Hop."],
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-3945",
            title="Summer",
            artist="Jan van Goyen",
            date="1625",
            description="This little painting symbolizes summer. It accompanies a painting of winter, which is also on view in this gallery.",
            subjects=["It accompanies a painting of winter, which is also on view in this gallery."],
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-349",
            title="Winter landscape",
            artist="Jacob Isaacksz van Ruisdael",
            date="1665",
            description="Ruisdael painted around 25 winter landscapes with low sunlight over snow and ice.",
            quality_score=99.5,
        ),
        _work(
            "rijksmuseum_SK-C-165",
            title="Winter landscape",
            artist="Barend Cornelis Koekkoek",
            date="1835",
            description="A snowy winter landscape along a frozen path.",
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-5020",
            title="Skating Competition on the Stadsgracht in Leeuwarden on 21 January 1809",
            artist="Nicolaas Baur",
            date="1809",
            description="During the winter season, everyone went out on the ice, and women participated in speed skating.",
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-3025",
            title="Portrait of Mr. and Mrs. Thijssen on the Ice",
            artist="Jacobus Sorensen",
            date="1810",
            description="Portrayed standing on the ice in winter.",
            quality_score=98.0,
        ),
        _work(
            "rijksmuseum_SK-A-1718",
            title="Winter Landscape with a Frozen River",
            artist="Aert van der Neer",
            date="1650",
            quality_score=97.0,
        ),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates, min_works=4, target_works=6)
    selected_ids = {item["canonical_id"] for item in result.selected}
    assert result.sufficient is True
    assert "rijksmuseum_SK-A-4836" not in selected_ids
    assert "rijksmuseum_SK-A-3232" not in selected_ids
    assert "rijksmuseum_SK-A-3945" not in selected_ids
    # "in Landscape Painting" commits to a genre: a portrait on the ice shows winter
    # but is not a landscape, so it is rejected instead of filling the carousel.
    assert "rijksmuseum_SK-A-3025" not in selected_ids
    assert selected_ids == {
        "rijksmuseum_SK-A-349",
        "rijksmuseum_SK-C-165",
        "rijksmuseum_SK-A-5020",
        "rijksmuseum_SK-A-1718",
    }
    portrait_ev = evaluate_topic_evidence(candidates[-2], topic)
    assert portrait_ev.qualified is False
    assert portrait_ev.rejection_reason.startswith("semantic_mismatch:genre")

    esther_ev = evaluate_topic_evidence(candidates[0], topic)
    assert esther_ev.qualified is False
    assert esther_ev.rejection_reason == "weak_name_only_match"


def test_artist_focused_topic_keeps_name_matching_even_for_common_word_surname() -> None:
    topic = {
        "topic_id": "artist_franz_xaver_winterhalter",
        "title_en": "Portraits by Franz Xaver Winter",
        "category": "artist_focus",
        "format_type": "B",
        "selection_criteria": {
            "artist": "Franz Xaver Winter",
            "min_works": 2,
            "target_works": 4,
        },
    }
    candidates = [
        _work("met_1", title="Portrait of a Lady", artist="Franz Xaver Winter", date="1850"),
        _work("met_2", title="Court Study", artist="Winter, Franz Xaver", date="1852"),
        _work("met_3", title="Winter Landscape", artist="Caspar David Friedrich", date="1811"),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates, min_works=2, target_works=4)
    assert result.sufficient is True
    assert {item["canonical_id"] for item in result.selected} == {"met_1", "met_2"}


def test_porcelain_cross_topic_rejects_terracotta_and_weak_dutch_matches_and_justifies_comparative_painting() -> None:
    topic = _porcelain_cross_topic()
    candidates = [
        _work(
            "rijksmuseum_SK-C-1750",
            title="Still Life of Fruit in a Terracotta Bowl",
            artist="Anthony Oberman",
            date="c. 1830",
            medium="olieverf op karton, opgespannen op spieraam",
            classification="Painting",
            culture="Dutch",
            description="Fruit arrangement painted in the Netherlands.",
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-A-1595",
            title="The Love Letter",
            artist="Johannes Vermeer",
            date="1669",
            medium="oil on canvas",
            classification="Painting",
            culture="Dutch",
            quality_score=99.5,
        ),
        _work(
            "rijksmuseum_SK-A-1105",
            title="Still Life with Flowers in a Greek Vase: Allegory of Spring",
            artist="Georgius Jacobus Johannes van Os",
            date="1817",
            medium="oil on canvas",
            classification="Painting",
            culture="Dutch",
            description="Van Os spent his career mainly in Paris, where he painted porcelain for the famous Sevres factory.",
            subjects=["Van Os spent his career mainly in Paris, where he painted porcelain for the famous Sevres factory."],
            quality_score=99.0,
        ),
        _work(
            "rijksmuseum_SK-C-149",
            title="Interior with a Mother Delousing her Child's Hair, known as 'A Mother's Duty'",
            artist="Pieter de Hooch",
            date="1660",
            medium="oil on canvas",
            classification="Painting",
            culture="Dutch",
            description="A mother inspects her child's head for lice in a sober Dutch interior, with Delft blue tiles and a box bed.",
            subjects=["A mother inspects her child's head for lice in a sober Dutch interior, with Delft blue tiles and a box bed."],
            quality_score=99.0,
        ),
        _work(
            "met_451833",
            title="Footed Dish with Foliate Rim in Imitation of Chinese Porcelain",
            artist="Unknown Artist",
            date="1530",
            source="met",
            museum="The Metropolitan Museum of Art",
            medium="Stonepaste; polychrome painted in blue under transparent glaze",
            classification="Ceramics",
            culture="",
            subjects=["Islamic Art", "Turkey"],
            quality_score=60.0,
        ),
        _work(
            "met_455543",
            title="Cup",
            artist="Unknown Artist",
            date="1750",
            source="met",
            museum="The Metropolitan Museum of Art",
            medium="Porcelain with gilding",
            classification="Ceramics",
            culture="",
            subjects=["Islamic Art", "Turkey"],
            quality_score=40.0,
        ),
        _work(
            "walters_12544",
            title="Tea Caddy or Covered Jar with Dragonfly",
            artist="Japanese Artist",
            date="1880",
            source="walters",
            museum="Walters Art Museum",
            medium="porcelain with enamels",
            classification="Painting",
            culture="Japanese",
            description="Cloisonne on porcelain tea caddy depicting one dragonfly.",
            quality_score=79.0,
        ),
        _work(
            "stadel_264",
            title="Still Life with Fruit and a Chinese Porcelain Bowl with Strawberries",
            artist="Harmen Loeding",
            date="1665",
            source="stadel",
            museum="Stadel Museum",
            medium="Oil on oak",
            classification="Painting",
            culture="German / European",
            subjects=["still life", "Oil on oak"],
            quality_score=85.0,
        ),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates, min_works=4, target_works=6)
    selected_ids = {item["canonical_id"] for item in result.selected}
    assert result.sufficient is True
    assert "rijksmuseum_SK-C-1750" not in selected_ids
    assert "rijksmuseum_SK-A-1595" not in selected_ids
    assert "rijksmuseum_SK-A-1105" not in selected_ids
    assert "rijksmuseum_SK-C-149" not in selected_ids
    assert selected_ids == {"met_451833", "met_455543", "walters_12544", "stadel_264"}

    stadel_item = next(item for item in result.selected if item["canonical_id"] == "stadel_264")
    assert stadel_item["topic_evidence"]["match_kind"] == "comparative_painting"
    assert "porcelain" in stadel_item["inclusion_reason_en"].lower()
    assert "comparative" in stadel_item["inclusion_reason_en"].lower() or "still life" in stadel_item["inclusion_reason_en"].lower()


def test_pure_object_topic_does_not_allow_paintings_and_reports_insufficient() -> None:
    topic = {
        "topic_id": "event_ming_maritime_porcelain",
        "title_en": "Trade Ceramics of the Ming Maritime Age",
        "category": "historical_event",
        "format_type": "F",
        "description_en": "Museum-verified ceramic and porcelain trade vessels of the Ming maritime era.",
        "selection_criteria": {
            "search_queries": ["Ming trade porcelain", "kraak porcelain"],
            "required_keywords": ["porcelain", "ceramic", "bowl", "chinese"],
            "min_works": 4,
            "target_works": 6,
        },
    }
    candidates = [
        _work(
            "met_455543",
            title="Porcelain Cup",
            medium="Porcelain with gilding",
            classification="Ceramics",
            source="met",
        ),
        _work(
            "stadel_264",
            title="Still Life with Fruit and a Chinese Porcelain Bowl with Strawberries",
            artist="Harmen Loeding",
            medium="Oil on oak",
            classification="Painting",
            source="stadel",
        ),
        _work(
            "rijksmuseum_SK-C-1750",
            title="Still Life of Fruit in a Terracotta Bowl",
            artist="Anthony Oberman",
            medium="Oil on canvas",
            classification="Painting",
            culture="Dutch",
        ),
    ]

    result = select_artworks_for_topic(topic, candidates=candidates, min_works=4, target_works=6)
    assert result.sufficient is False
    assert [item["canonical_id"] for item in result.selected] == ["met_455543"]
    assert any("Insufficient verified artworks" in note for note in result.notes)
