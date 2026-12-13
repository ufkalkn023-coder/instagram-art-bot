"""Layer split keeps noun phrases whole (round 4b, Pearls cover pkg-3e8298a8).

Layered compositions (subject-depth sandwich, knockout bridge) put the first part of the
headline on one type layer and the rest on another. The Pearls cover showed
"PEARLS FROM QUIET" behind the subject and "Rooms to Theater Boxes" in the front band: the
balanced fallback split chose the most even break, which fell inside the phrase
"Quiet Rooms". A break must fall at a phrase boundary (before a preposition, article or
conjunction, or after punctuation) whenever the headline has one.
"""

from __future__ import annotations

import pytest

from src.cover_lab.creative_director import split_headline_for_layers


def _parts(headline: str) -> tuple[str, str, str]:
    lines, connector = split_headline_for_layers(headline)
    assert len(lines) == 2
    return lines[0], connector, lines[1]


def test_pearls_headline_keeps_quiet_rooms_on_one_layer():
    top, connector, bottom = _parts("Pearls From Quiet Rooms to Theater Boxes")
    assert not (top.endswith("Quiet") and bottom.startswith("Rooms"))
    # Both layers together still read the full headline in order.
    assert " ".join(p for p in (top, connector, bottom) if p) == "Pearls From Quiet Rooms to Theater Boxes"


@pytest.mark.parametrize("headline,phrase", [
    ("Pearls From Quiet Rooms to Theater Boxes", "Quiet Rooms"),
    ("Pearls From Quiet Rooms to Theater Boxes", "Theater Boxes"),
    ("Loneliness and Quiet Solitude in Painting", "Quiet Solitude"),
    ("Crowded Bouquets, Bare Branches, Glazed Petals", "Bare Branches"),
    ("When Narcissus's Reflection Stays Out of Frame", "Out of Frame"),  # two-word preposition
])
def test_a_modifier_and_its_noun_stay_on_the_same_layer(headline, phrase):
    top, _, bottom = _parts(headline)
    assert phrase in top or phrase in bottom


def test_a_headline_without_any_phrase_boundary_keeps_the_balanced_split():
    # No function word and no punctuation: the old balanced choice is unchanged.
    assert split_headline_for_layers("Dutch Dewdrops Meet Cezanne's Tilted Tables") == (
        ["Dutch Dewdrops Meet", "Cezanne's Tilted Tables"], "")
