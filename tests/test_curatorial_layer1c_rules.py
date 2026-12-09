"""Layer 1c deterministic coverage rules: name folding, compound terms, parsing and medium.

Every topic and artwork here is invented for the test. None is an evaluation topic or a
real catalogue record, so the rules are tested as general behaviour, not as fixes for
named cases.
"""

from __future__ import annotations

from src.curatorial_relevance import PRIMARY, SECONDARY, assess_artwork_relevance
from src.curatorial_selector import matches_artist_criteria
from src.editorial_memory import normalize_text
from src.museum_pool import normalize_artist_name
from src.text_folding import fold_diacritics


def _work(cid: str, title: str, *, artist: str = "Unknown Master", subjects: tuple[str, ...] = (),
          description: str = "", medium: str = "Oil on canvas", classification: str = "Painting",
          date: str = "1850", **extra) -> dict:
    rec = {
        "canonical_id": cid,
        "source": cid.split("_", 1)[0],
        "title": title,
        "artist_name": artist,
        "creation_date": date,
        "medium": medium,
        "classification": classification,
        "subjects": list(subjects),
        "description": description,
    }
    rec.update(extra)
    return rec


# --- 1. Accent- and diacritic-insensitive names ---------------------------------------------


def test_fold_handles_letters_that_nfkd_does_not_decompose():
    assert fold_diacritics("Søren Ærøskøbing") == "Soren Aeroskobing"
    assert fold_diacritics("Œuvre Straße Łukasz Đorđe Þór") == "Oeuvre Strasse Lukasz Dorde Thor"
    assert fold_diacritics("Müller Çelik Şahin Éloïse Ångström") == "Muller Celik Sahin Eloise Angstrom"


def test_normalizers_fold_instead_of_splitting_words():
    assert normalize_text("Kjeld Brøndsted") == "kjeld brondsted"
    assert normalize_artist_name("Kjeld Brøndsted") == "kjeld brondsted"


def test_artist_match_ignores_diacritics_in_either_spelling():
    assert matches_artist_criteria("Kjeld Brøndsted", "Kjeld Brondsted")
    assert matches_artist_criteria("Brondsted, Kjeld", "Kjeld Brøndsted")
    assert matches_artist_criteria("Ilse Sćepanović", "Ilse Scepanovic")
    # Folding never merges two different surnames.
    assert not matches_artist_criteria("Kjeld Brandsted", "Kjeld Brondsted")


ARTIST_TOPIC = {
    "topic_id": "artist_focus_kjeld_brondsted",
    "category": "artist_focus",
    "title_en": "Pale Rooms of Kjeld Brondsted",
    "selection_criteria": {"search_queries": ["Kjeld Brondsted", "Brondsted interior"],
                           "artist": "Kjeld Brondsted"},
}


def test_artist_topic_written_without_diacritics_accepts_the_accented_record():
    work = _work("smk_x1", "Interior with an Open Door", artist="Kjeld Brøndsted")
    result = assess_artwork_relevance(work, ARTIST_TOPIC)
    assert result.rejection_reason != "artist_mismatch"
    assert result.tier in (PRIMARY, SECONDARY)


PLACE_TOPIC = {
    "topic_id": "geo_vaxholm_harbors",
    "category": "geography_city",
    "title_en": "Vaxholm Harbor Mornings",
    "selection_criteria": {"search_queries": ["Vaxholm harbor", "Vaxholm"]},
}


def test_place_term_matches_accented_metadata():
    work = _work("nm_x2", "Morning at Våxholm", subjects=("harbor",))
    assert assess_artwork_relevance(work, PLACE_TOPIC).tier == PRIMARY
