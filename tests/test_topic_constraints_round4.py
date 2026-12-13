"""Round 4 owner decisions in the selector.

K8 (PREF-024): topics about a material or surface quality ("Luster of Pearls") drop drawings and
pen works that cannot carry the topic visually; topics about line, ink or prints keep them.
K9 (PREF-025): an "across cultures" topic holds works from at least 3 cultural regions.
"""

from __future__ import annotations

import pytest

from src.curatorial_selector import select_artworks_for_topic
from src.topic_constraints import cultural_region, derive_topic_constraints
from tests.test_topic_constraints_round3 import PEARLS, _art


@pytest.mark.parametrize("title", [
    "Luster of Pearls in European Portraiture",
    "How Old Masters Painted Silk, Lace, and Glass",
    "Gold Chains and Jewels Painted With Tiny Highlights",
    "Hammered Silver: Reflections on Polished Trays",
    "Velvet Skin and Bloom: Peaches and Grapes in Paint",
])
def test_k8_material_topics_drop_drawings(title):
    assert derive_topic_constraints({"title_en": title}).exclude_drawings is True


@pytest.mark.parametrize("title", [
    "The Dutch Golden Age in Quiet Detail (1600-1675)",      # a period, not a material
    "Golden Hour: Long Shadows Across Late-Afternoon Fields",  # light, not a material
    "Sumi and Silk: Painting With Only Black Ink and Water",   # an ink topic
    "Two Print Worlds: Bold Woodcut Line vs Velvet Etching Shadow",
    "Drypoint: How Scratched Copper Creates Velvety Blacks",
    "Narcissus at the Pool: Reflection and Self-Deception",
    "Unguarded Moments: Portraits Without Social Armor",
    "Gold Rush California in Early Prints and Landscapes",
])
def test_k8_does_not_touch_line_period_light_or_metaphor_topics(title):
    assert derive_topic_constraints({"title_en": title}).exclude_drawings is False


@pytest.mark.parametrize("medium,classification,ok", [
    ("pen and brown ink on laid paper", "Drawing", False),   # the Isaac Fuller sheet
    ("black and white chalk on blue paper", "", False),
    ("graphite on wove paper", "Works on Paper", False),
    ("Oil on canvas", "Painting", True),
    ("Painting", "", True),
    ("pastel on paper", "Pastel", True),                      # colour pigment carries a surface
    ("pastel on paper", "Drawing", True),                     # museums file pastels under drawings
    ("black chalk and pastel on paper", "Drawing", True),
    ("pen and brown ink, brown wash", "Drawing", False),
    ("watercolor and gouache on paper", "", True),
])
def test_k8_drawing_detection(medium, classification, ok):
    c = derive_topic_constraints(PEARLS)
    assert c.medium_ok({"medium": medium, "classification": classification}) is ok


def test_k8_pearls_selection_drops_the_pen_drawing():
    candidates = [
        _art("aic_1", title="Woman with a Pearl Necklace", artist="Johannes Vermeer", date="1662"),
        _art("aic_2", title="Young Woman with a Pearl Necklace", artist="Isaac Fuller", date="1660",
             medium="pen and brown ink on laid paper", classification="Drawing"),
        _art("aic_3", title="Portrait of a Lady with Pearls", artist="Anthony van Dyck", date="1630"),
    ]
    result = select_artworks_for_topic(PEARLS, candidates=candidates, min_works=1, target_works=3)
    ids = {item["canonical_id"] for item in result.selected}
    assert ids == {"aic_1", "aic_3"} and result.rejected_counts.get("technique_mismatch") == 1


@pytest.mark.parametrize("title,expected", [
    ("How Different Cultures Painted the Same Subject: Flowers", 3),
    ("The Oud and the Lute: Shared Strings Across Cultures", 3),
    ("Birds in Flight and Still Branches Across Cultures", 3),
    ("Still Life Compared: Dutch Precision vs French Softness", 0),
    ("Paradise Gardens in Persian and Mughal Painting", 0),
])
def test_k9_cross_cultural_titles_need_three_regions(title, expected):
    assert derive_topic_constraints({"title_en": title}).min_regions == expected


@pytest.mark.parametrize("culture,region", [
    ("Netherlands", "europe"), ("Dutch", "europe"), ("French", "europe"), ("China", "east_asia"),
    ("Japan", "east_asia"), ("India, Mughal", "south_asia"), ("Iran", "west_asia_islamic"),
    ("Ottoman", "west_asia_islamic"), ("American", "americas"), ("", None),
])
def test_k9_regions(culture, region):
    assert cultural_region({"culture": culture}) == region


FLOWERS = {
    "topic_id": "compare_flowers_across_cultures", "category": "comparative_art",
    "title_en": "How Different Cultures Painted the Same Subject: Flowers",
    "selection_criteria": {"required_keywords": ["flower", "flowers"], "min_works": 1, "target_works": 4},
}


def _flower(cid: str, culture: str, artist: str) -> dict:
    return _art(cid, title=f"Flowers {cid}", artist=artist, date="1700", culture=culture,
                description="A study of flowers in a vase.")


def test_k9_selection_reaches_three_regions_when_the_supply_has_them():
    candidates = [
        _flower("aic_d1", "Dutch", "Rachel Ruysch"), _flower("aic_d2", "Dutch", "Jan van Huysum"),
        _flower("aic_f1", "French", "Henri Fantin-Latour"), _flower("aic_c1", "China", "Yun Shouping"),
        _flower("aic_m1", "India, Mughal", "Mansur"),
    ]
    result = select_artworks_for_topic(FLOWERS, candidates=candidates, min_works=1, target_works=4)
    regions = {cultural_region(item) for item in result.selected}
    assert {"europe", "east_asia", "south_asia"} <= regions and result.sufficient


def test_k9_two_regions_only_is_a_shortfall_not_a_filled_package():
    candidates = [
        _flower("aic_d1", "Dutch", "Rachel Ruysch"), _flower("aic_d2", "Dutch", "Jan van Huysum"),
        _flower("aic_f1", "French", "Henri Fantin-Latour"), _flower("aic_c1", "China", "Yun Shouping"),
    ]
    result = select_artworks_for_topic(FLOWERS, candidates=candidates, min_works=1, target_works=4)
    assert result.sufficient is False
    assert any("cross_cultural_regions" in note for note in result.notes)


def test_k8_keeps_pastels_in_pastel_topics():
    c = derive_topic_constraints({"title_en": "Velvety Air: The Soft Atmosphere of Pastel"})
    assert c.exclude_drawings is True
    assert c.medium_ok({"medium": "Pastel on tan wove paper", "classification": "Drawings and Watercolors"})
