"""Single artist alias source for the editorial gate (follow-up 2026-12-09)."""

from __future__ import annotations

import pytest

from src.curatorial_relevance import build_topic_profile, headline_alignment_terms, headline_names_topic
from src.curatorial_selector import matches_artist_criteria
from src.curatorial_topics import load_topic_pool


@pytest.mark.parametrize(
    "candidate, required",
    [
        ("Rembrandt Harmensz. van Rijn", "Rembrandt"),
        ("Rembrandt Harmenszoon van Rijn", "Rembrandt van Rijn"),
        ("Domenikos Theotokopoulos", "El Greco"),
        ("El Greco (Domenikos Theotokopoulos)", "El Greco"),
        ("Antoon van Dyck", "Anthony van Dyck"),
        ("Sir Anthony van Dyck", "Anthony van Dyck"),
        ("Michelangelo Merisi da Caravaggio", "Caravaggio"),
        ("Michelangelo Merisi", "Caravaggio"),
        ("Tiziano Vecellio", "Titian"),
        ("Raffaello Sanzio", "Raphael"),
        ("Jacopo Robusti", "Tintoretto"),
        ("Pieter Brueghel the Elder", "Pieter Bruegel the Elder"),
        ("Joseph Mallord William Turner", "J. M. W. Turner"),
        ("Giovanni Antonio Canal", "Canaletto"),
    ],
)
def test_alias_forms_match_the_required_artist(candidate: str, required: str) -> None:
    assert matches_artist_criteria(candidate, required)


@pytest.mark.parametrize(
    "candidate, required",
    [
        ("Katsushika Hokusai II", "Katsushika Hokusai"),  # stock judge flag: a different artist
        ("Follower of Rembrandt", "Rembrandt"),
        ("Pieter Brueghel the Younger", "Pieter Bruegel the Elder"),
        ("Jan Brueghel the Elder", "Pieter Bruegel the Elder"),
        ("Michelangelo Buonarroti", "Caravaggio"),
        ("Raphaelle Peale", "Raphael"),
    ],
)
def test_other_artists_still_do_not_match(candidate: str, required: str) -> None:
    assert not matches_artist_criteria(candidate, required)


def test_headline_terms_come_from_the_alias_table():
    def terms(artist: str, title: str) -> list[str]:
        return headline_alignment_terms(build_topic_profile(
            {"topic_id": "artist_focus_x", "category": "artist_focus", "title_en": title,
             "selection_criteria": {"artist": artist}}))

    assert "rembrandt" in terms("Rembrandt van Rijn", "Portraits")
    assert "bruegel" in terms("Pieter Bruegel the Elder", "Village Life")
    assert "elder" not in terms("Pieter Bruegel the Elder", "Village Life")
    assert {"van dyck", "dyck"} & set(terms("Anthony van Dyck", "Genoa"))
    assert "greco" in terms("El Greco", "Toledo")
    assert "caravaggio" in terms("Caravaggio", "Rome")


def test_every_artist_topic_title_names_its_artist():
    """Regression: each pool artist topic must be able to pass title_content_alignment
    with its own title, so the alias table covers how titles name artists."""
    missing = []
    for topic in load_topic_pool():
        artist = (topic.get("selection_criteria") or {}).get("artist")
        if artist and not headline_names_topic(topic["title_en"], build_topic_profile(topic)):
            missing.append((artist, topic["title_en"]))
    assert missing == []
