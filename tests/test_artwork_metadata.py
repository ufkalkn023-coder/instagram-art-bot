"""Normalized artist, museum and date facts shared by the caption and similarity code."""

import pytest

from src.artwork_metadata import (
    ArtworkDateCertainty,
    normalize_artist_identity,
    normalize_museum_identity,
    parse_artwork_date,
)


def test_identity_normalization_is_exact_deterministic_and_alias_controlled():
    assert normalize_artist_identity("Van Gogh, Vincent") == normalize_artist_identity(
        "Vincent van Gogh"
    )
    assert normalize_artist_identity("Vincent W. van Gogh") != normalize_artist_identity(
        "Vincent van Gogh"
    )
    assert normalize_museum_identity("The Metropolitan Museum of Art") != (
        normalize_museum_identity("The Met")
    )


@pytest.mark.parametrize(
    "raw,representative,certainty",
    [
        ("1888", 1888, ArtworkDateCertainty.EXACT),
        ("c. 1888", 1888, ArtworkDateCertainty.APPROXIMATE),
        ("1888–1890", 1889, ArtworkDateCertainty.RANGE),
        ("ca. 1750", 1750, ArtworkDateCertainty.APPROXIMATE),
        ("17th century", 1649, ArtworkDateCertainty.CENTURY),
    ],
)
def test_coarse_date_parser_preserves_uncertainty(raw, representative, certainty):
    parsed = parse_artwork_date(raw)
    assert parsed is not None
    assert parsed.representative_year == representative
    assert parsed.certainty is certainty
    assert parse_artwork_date("date unknown") is None

