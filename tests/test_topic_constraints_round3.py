"""Round 3 (2026-12-09): hard topic constraints in the selector, from the follow-up fit scan.

a) culture terms are a hard filter; a generic keyword ("garden") alone never qualifies a work
b) technique/support constraints in the topic definition eliminate works, not only score them
c) period and technique words in the topic title become selection criteria
d) several museum impressions of the same print collapse to one
"""

from __future__ import annotations

import pytest

from src.curatorial_selector import select_artworks_for_topic
from src.topic_constraints import derive_topic_constraints


def _art(cid: str, *, title: str, artist: str, date: str, medium: str = "Oil on canvas",
         culture: str = "", classification: str = "Painting", description: str = "") -> dict:
    return {
        "canonical_id": cid, "source": cid.split("_", 1)[0], "source_id": cid.split("_", 1)[-1],
        "title": title, "artist_name": artist, "creation_date": date, "medium": medium,
        "culture": culture, "classification": classification, "museum_name": "Test Museum",
        "is_public_domain": True, "rights_status": "CONFIRMED_PUBLIC_DOMAIN",
        "description": description or f"{title}.", "image_url": f"https://example.org/{cid}.jpg",
        "image_width": 1600, "image_height": 1200, "tags": [],
    }


PERSIAN = {
    "topic_id": "cross_persian_miniature_gardens", "category": "cross_cultural_dialogue",
    "title_en": "Paradise Gardens in Persian and Mughal Painting",
    "description_en": "Jewel-like manuscript paintings where tiled courtyards, cypresses, and flowing streams map an ideal garden.",
    "selection_criteria": {"required_keywords": ["persian", "iran", "mughal", "india", "garden", "manuscript", "foliage"],
                           "min_works": 1, "target_works": 6},
}
GOLD = {
    "topic_id": "tech_gold_leaf_tempera", "category": "artistic_technique",
    "title_en": "Gold Leaf and Egg Tempera on Medieval and Early Renaissance Panels",
    "description_en": "Burnished gold grounds and crisp egg-tempera brushwork designed to shimmer in candlelit chapels.",
    "selection_criteria": {"required_keywords": ["tempera", "gold", "panel"], "medium_hints": ["tempera", "gold"],
                           "min_works": 1, "target_works": 6},
}
PEARLS = {
    "topic_id": "motif_pearls_and_earrings", "category": "motif_symbol",
    "title_en": "Luster of Pearls in European Portraiture",
    "description_en": "Pearl earrings and necklaces catching light in portraits.",
    "selection_criteria": {"required_keywords": ["pearl", "pearls", "earring", "necklace"], "min_works": 1, "target_works": 6},
}
HOKUSAI = {
    "topic_id": "artist_hokusai_waves_peaks", "category": "artist_focus",
    "title_en": "Katsushika Hokusai Beyond the Great Wave",
    "selection_criteria": {"artist": "Katsushika Hokusai", "medium_hints": ["woodblock", "print"],
                           "min_works": 1, "target_works": 6},
}


def _ids(result) -> set[str]:
    return {item["canonical_id"] for item in result.selected}


def test_a_culture_is_a_hard_filter_and_garden_alone_never_qualifies():
    candidates = [
        _art("cma_1", title="Garden party of the emperor", artist="Basavana", date="c. 1596",
             medium="Gum tempera, ink, and gold on paper", culture="Mughal India, court of Akbar"),
        _art("mia_77", title="Luxembourg Gardens at Twilight", artist="John Singer Sargent", date="1879",
             culture="France, United States"),
        _art("nga_136019", title="George Moore in the Artist's Garden", artist="Edouard Manet", date="c. 1879"),
    ]
    result = select_artworks_for_topic(PERSIAN, candidates=candidates, min_works=1, target_works=3)
    assert _ids(result) == {"cma_1"}
    assert result.rejected_counts.get("culture_mismatch") == 1  # Sargent: metadata names France/US
    assert result.rejected_counts.get("culture_unverified") == 1  # Manet: silent metadata, Asian topic


def test_a_silent_metadata_still_passes_a_european_topic_but_a_contradiction_does_not():
    """Curator layer 1b lesson (STATE.md): a culture filter must not drop European works whose
    museum leaves culture empty (Pearls, Antwerp)."""
    candidates = [
        _art("wd_1", title="Woman with a Pearl Necklace", artist="Johannes Vermeer", date="1664"),
        _art("cma_2", title="Lady with pearl earrings", artist="Unknown", date="1750", culture="China, Qing dynasty"),
    ]
    result = select_artworks_for_topic(PEARLS, candidates=candidates, min_works=1, target_works=2)
    assert _ids(result) == {"wd_1"}


def test_b_support_and_technique_eliminate_instead_of_scoring():
    candidates = [
        _art("cma_115783", title="Death of the Virgin", artist="Master of Heiligenkreuz", date="c. 1400",
             medium="tempera and oil with gold on panel", culture="Austria"),
        _art("cma_101355", title="A Royal Picnic on a Terrace", artist="Muhammad Ali", date="c. 1450",
             medium="Gum tempera and gold on paper", culture="Mughal India"),
        _art("cma_3", title="Saint with gold ground", artist="Sienese Master", date="c. 1350",
             medium="Oil and gold on canvas", culture="Italy"),
    ]
    result = select_artworks_for_topic(GOLD, candidates=candidates, min_works=1, target_works=3)
    assert _ids(result) == {"cma_115783"}
    assert result.rejected_counts.get("technique_mismatch") == 2


def test_b_medium_hints_are_hard_for_an_artist_topic():
    candidates = [
        _art("aic_1", title="South Wind, Clear Sky", artist="Katsushika Hokusai", date="1830/33",
             medium="Color woodblock print; oban", culture="Japan"),
        _art("mia_8581", title="Manzai Performers", artist="Katsushika Hokusai", date="c. 1816",
             medium="Hanging scroll (nikuhitsu), ink and color on silk", culture="Japan"),
    ]
    result = select_artworks_for_topic(HOKUSAI, candidates=candidates, min_works=1, target_works=2)
    assert _ids(result) == {"aic_1"}


def test_b_dutch_museum_media_are_read_in_english():
    topic = {"topic_id": "tech_impasto_thick_paint", "category": "artistic_technique",
             "title_en": "Impasto: When Paint Leaves the Flat Surface",
             "selection_criteria": {"medium_hints": ["oil on canvas"], "min_works": 1, "target_works": 2}}
    constraints = derive_topic_constraints(topic)
    assert constraints.medium_ok({"medium": "olieverf op doek"})
    assert not constraints.medium_ok({"medium": "pen and brown ink on paper"})


def test_c_title_period_and_technique_become_criteria():
    c = derive_topic_constraints(GOLD)
    assert c.year_range is not None and c.year_range[0] <= 1300 and 1500 <= c.year_range[1] <= 1550
    assert {"panel", "egg tempera"} <= set(c.media_terms)  # "on ... Panels" support + egg tempera
    assert set(c.hint_terms) == {"tempera", "gold"}  # medium_hints: any one must hold
    explicit = derive_topic_constraints({"title_en": "Antwerp's Flemish Baroque Studios (1605-1665)",
                                         "selection_criteria": {"year_range": [1605, 1665]}})
    assert explicit.year_range is None  # explicit criteria are never overridden
    assert derive_topic_constraints({"title_en": "Golden Ruin Light of the Roman Campagna"}).cultures == ()


def test_c_title_period_rejects_out_of_range_works():
    candidates = [
        _art("cma_115783", title="Death of the Virgin", artist="Master of Heiligenkreuz", date="c. 1400",
             medium="tempera with gold on panel", culture="Austria"),
        _art("cma_late", title="Madonna on gold ground", artist="Late Follower", date="1780",
             medium="tempera with gold on panel", culture="Italy"),
    ]
    result = select_artworks_for_topic(GOLD, candidates=candidates, min_works=1, target_works=2)
    assert _ids(result) == {"cma_115783"}
    assert result.rejected_counts.get("year_range_mismatch") == 1


def test_d_several_impressions_of_one_print_collapse_to_one():
    wave = "Under the Wave off Kanagawa (Kanagawa oki nami ura), also known as The Great Wave"
    candidates = [
        _art("aic_24645", title=wave, artist="Katsushika Hokusai", date="1830/33", medium="Color woodblock print; oban"),
        _art("aic_77333", title=wave, artist="Katsushika Hokusai", date="1830/33", medium="Color woodblock print; oban"),
        _art("aic_89503", title=wave, artist="Katsushika Hokusai", date="1830/33", medium="Color woodblock print; oban"),
        _art("aic_1", title="South Wind, Clear Sky", artist="Katsushika Hokusai", date="1830/33",
             medium="Color woodblock print; oban"),
    ]
    result = select_artworks_for_topic(HOKUSAI, candidates=candidates, min_works=1, target_works=4)
    assert len(_ids(result) & {"aic_24645", "aic_77333", "aic_89503"}) == 1
    assert "aic_1" in _ids(result)
    assert result.rejected_counts.get("duplicate_impression") == 2


def test_d_distinct_paintings_with_the_same_title_are_kept():
    topic = {"topic_id": "artist_rembrandt_x", "category": "artist_focus", "title_en": "Rembrandt Looks at Himself",
             "selection_criteria": {"artist": "Rembrandt van Rijn", "min_works": 1, "target_works": 2}}
    candidates = [
        _art("nga_79", title="Self-Portrait", artist="Rembrandt van Rijn", date="1659"),
        _art("met_1", title="Self-Portrait", artist="Rembrandt van Rijn", date="1660"),
    ]
    result = select_artworks_for_topic(topic, candidates=candidates, min_works=1, target_works=2)
    assert _ids(result) == {"nga_79", "met_1"}



@pytest.mark.parametrize("title", [
    "Bruges: Still Water and Medieval Stone",                     # medieval subject, 19th-century views
    "Vertical Silence: Gothic Cathedral Interiors in Paint",
    "Greek Myths Reimagined: Ancient Vases vs Baroque Canvases",  # one side has no period
    "Skin and Light: Oil Portraiture vs 18th-Century Pastel",
    "Two Dragons: Imperial Wisdom vs Medieval Myth",
    "Microscopic Relief: Medieval and Asian Ivory Carving",
    "Anatolian and Persian Carpets in Renaissance Painting",      # depicted carpets, not makers
    "Jewel Pigments: From Persian Manuscripts to Modern Color",
    "Revolution and Woodblock: Art of 1830",
    "Flowers in Oil vs Botanical Watercolor: Two Kinds of Truth",
    "From Asian Woodblocks to European Metal Type",
    "Blue and White Porcelain Traveling From China to Dutch Tables",
])
def test_thematic_words_in_titles_are_not_constraints(title):
    c = derive_topic_constraints({"title_en": title, "category": "cross_cultural_dialogue"})
    if "Anatolian" in title:
        assert "persian" not in c.cultures
        return
    assert (c.cultures, c.media_terms, c.year_range) == ((), (), None), c


def test_mixed_culture_titles_form_a_union():
    c = derive_topic_constraints({"title_en": "Sky Maps: Constellations Across Islamic and European Art"})
    assert set(c.cultures) == {"islamic", "european"}
    c = derive_topic_constraints({"title_en": "Cats in European Painting vs Japanese Woodblock Prints"})
    assert set(c.cultures) == {"european", "japanese"}
    assert derive_topic_constraints({"title_en": "Dry Pigment: The Velvety Glow of 18th- and 19th-Century Pastel"}
                                    ).year_range == (1700, 1899)


def test_every_culture_named_on_a_constrained_side_joins_the_union():
    c = derive_topic_constraints({"title_en": "Japanese Woodblocks and French Impressionist Framing"})
    assert set(c.cultures) == {"japanese", "french"}
    french_painting = _art("aic_81537", title="Bordighera", artist="Claude Monet", date="1884", culture="France")
    assert c.culture_verdict(french_painting) is None


def test_media_named_before_the_support_phrase_are_all_required():
    """'Gold Leaf and Egg Tempera on ... Panels': a tempera panel without gold is not the topic."""
    c = derive_topic_constraints(GOLD)
    assert {"gold", "egg tempera", "panel"} <= set(c.media_terms)
    assert not c.medium_ok({"medium": "tempera on panel"})
    assert c.medium_ok({"medium": "tempera and gold on panel"})
    assert derive_topic_constraints({"title_en": "Gold Leaf and Lyricism of the Sienese School"}).media_terms == ()
