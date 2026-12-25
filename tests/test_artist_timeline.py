"""Artist life timeline slide: museum-stated dates only, no slide on doubt (#99, 2026-12-15)."""
import json

import pytest

from src.artist_timeline import (
    LifeDates,
    build_timeline,
    life_dates,
    timeline_html,
    timeline_title,
    work_event,
)

MET = ("museum:met", "Caravaggio (Michelangelo Merisi)",
       json.dumps({"artistDisplayName": "Caravaggio (Michelangelo Merisi)", "artistBeginDate": "1571",
                   "artistEndDate": "1610"}))
CLE = ("museum:cleveland", "Caravaggio",
       json.dumps({"creators": [{"description": "Caravaggio (Italian, 1571–1610)", "birth_year": "1571",
                                 "death_year": "1610"}]}))
MIA = ("museum:mia", "Caravaggio", json.dumps({"artist": "Caravaggio", "life_date": "Italian, 1571–1610"}))


def test_agreeing_museums_give_life_dates_with_their_names():
    life = life_dates("Caravaggio", [MET, CLE, MIA])
    assert (life.birth, life.death, life.records) == (1571, 1610, 3)
    assert life.sources == ("Cleveland Museum of Art", "Minneapolis Institute of Art",
                            "The Metropolitan Museum of Art")


def test_disagreement_uncertain_years_or_other_artists_give_nothing():
    other = ("museum:met", "Caravaggio", json.dumps({"artistDisplayName": "Caravaggio",
                                                     "artistBeginDate": "1573", "artistEndDate": "1610"}))
    assert life_dates("Caravaggio", [MET, other]) is None
    uncertain = ("museum:mia", "Titian", json.dumps({"artist": "Titian", "life_date": "Italian, 1488/90–1576"}))
    assert life_dates("Titian", [uncertain]) is None
    peale = ("museum:met", "Rembrandt Peale", json.dumps({"artistDisplayName": "Rembrandt Peale",
                                                          "artistBeginDate": "1778", "artistEndDate": "1860"}))
    assert life_dates("Rembrandt van Rijn", [peale]) is None


def _art(title, date, artist="Caravaggio"):
    return {"title": title, "date": date, "artist": artist}


LIFE = LifeDates(1571, 1610, ("The Metropolitan Museum of Art",), 1)
WORKS = [_art("The Musicians", "1597"), _art("The Denial of Saint Peter", "1610"),
         _art("Boy Peeling Fruit", "c. 1592/1593", artist="Michelangelo Merisi da Caravaggio")]


def test_timeline_orders_works_and_marks_uncertain_dates():
    timeline = build_timeline("Caravaggio", WORKS, LIFE)
    assert [(e.label, e.title) for e in timeline.events] == [
        ("c. 1592", "Boy Peeling Fruit"), ("1597", "The Musicians"), ("1610", "The Denial of Saint Peter")]


@pytest.mark.parametrize("topic, museum, shown", [
    ("Jean-Francois Millet", ["Jean-François Millet"], "Jean-François Millet"),
    ("Jean Simeon Chardin", ["Jean-Baptiste-Siméon Chardin", "Jean Siméon Chardin"], "Jean Siméon Chardin"),
    ("Edouard Vuillard", ["Edouard Vuillard", "Édouard Vuillard"], "Édouard Vuillard"),
    ("Eugène Atget", ["Eugene Atget"], "Eugène Atget"),  # a museum without accents takes none away
    ("Honore Daumier", ["HONORÉ DAUMIER"], "Honore Daumier"),  # more than accents differ
])
def test_the_name_is_spelled_as_the_museum_spells_it(topic, museum, shown):
    works = [_art(f"Work {i}", str(1860 + i), museum[i % len(museum)]) for i in range(3)]
    timeline = build_timeline(topic, works, LifeDates(1800, 1950, ("Cleveland Museum of Art",), 1))
    assert timeline.artist == shown
    assert f">{shown}<" in timeline_html(timeline)


def test_no_slide_for_other_artists_dates_outside_life_or_too_few_works():
    assert build_timeline("Caravaggio", WORKS, None) is None
    assert build_timeline("Caravaggio", WORKS[:2], LIFE) is None
    assert build_timeline("Caravaggio", [*WORKS, _art("Lute Player", "1625", "Valentin de Boulogne")], LIFE) is None
    assert build_timeline("Caravaggio", [*WORKS, _art("Late copy", "1650")], LIFE) is None
    assert work_event(_art("Undated", "17th century")) is None


def test_titles_are_one_short_line_without_series_or_dashes():
    assert timeline_title("Chrysanthemum and Horsefly, from an untitled series of Large Flowers") == \
        "Chrysanthemum and Horsefly"
    assert timeline_title("Nihonbashi, from the series Fifty-three Stations (Tokaido)") == "Nihonbashi"
    assert "—" not in timeline_title("Portrait — study")
    assert len(timeline_title("A " * 60)) <= 47


def test_slide_html_names_the_sources_and_has_no_em_dash():
    html = timeline_html(build_timeline("Caravaggio", WORKS, LIFE))
    assert "Caravaggio" in html and "1571–1610" in html and "BORN 1571" in html and "DIED 1610" in html
    assert "Life dates from the museum records of The Metropolitan Museum of Art." in html
    assert "—" not in html


def test_slide_renders_and_passes_slide_qa(tmp_path):
    from src.artist_timeline import render_timeline_slide

    probe = render_timeline_slide(build_timeline("Caravaggio", WORKS, LIFE), tmp_path / "timeline.jpg")
    assert probe["size"] == [1080, 1350]
    assert [i for i in probe["qa_issues"] if not i.startswith("phone_")] == []


@pytest.mark.parametrize(("date", "label"), [
    ("1597", "1597"), ("c. 1597", "c. 1597"), ("ca. 1597", "c. 1597"), ("1597–98", "c. 1597"), ("1597-1600", "c. 1597"),
    ("1590s", None), ("after 1597", None), ("before 1597", None), ("probably 1597", None), ("possibly c. 1597", None)])
def test_a_date_that_is_not_one_year_is_never_shown_as_exact(date, label):
    event = work_event(_art("The Musicians", date))
    assert (event and event.label) == label
