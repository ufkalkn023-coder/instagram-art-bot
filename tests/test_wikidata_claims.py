"""Museum and date chosen from a Wikidata item's statements (src/wikidata_claims.py)."""

from __future__ import annotations

import json

import pytest

from src import wikidata_claims as wc

NG, TATE, TATE_BRITAIN = "Q180788", "Q430682", "Q195436"
LOUVRE, LOUVRE_PAINTINGS, ORSAY = "Q19675", "Q3044768", "Q23402"
FUHRERMUSEUM, COLLECTING_POINT, RCE, RIJKS = "Q475667", "Q1053735", "Q18600731", "Q190804"
MANNHEIM, BERLIN, PARIS_ROOM = "Q1", "Q165631", "Q18572786"
CIRCA = "Q5727902"

PLACES = {
    NG: wc.Place(NG, "National Gallery"), TATE: wc.Place(TATE, "Tate"),
    TATE_BRITAIN: wc.Place(TATE_BRITAIN, "Tate Britain", parents=(TATE,)),
    LOUVRE: wc.Place(LOUVRE, "Louvre"), LOUVRE_PAINTINGS: wc.Place(LOUVRE_PAINTINGS, "Department of Paintings", (LOUVRE,)),
    PARIS_ROOM: wc.Place(PARIS_ROOM, "Room 709", (LOUVRE,)), ORSAY: wc.Place(ORSAY, "Musée d'Orsay"),
    FUHRERMUSEUM: wc.Place(FUHRERMUSEUM, "Führermuseum"), RIJKS: wc.Place(RIJKS, "Rijksmuseum"),
    COLLECTING_POINT: wc.Place(COLLECTING_POINT, "Munich Central Collecting Point"),
    RCE: wc.Place(RCE, "Cultural Heritage Agency of the Netherlands Art Collection"),
    MANNHEIM: wc.Place(MANNHEIM, "Kunsthalle Mannheim"), BERLIN: wc.Place(BERLIN, "Gemäldegalerie"),
}


def item(value, rank="normal", **qualifiers):
    """One P195 / P276 statement."""
    return {"rank": rank, "mainsnak": {"snaktype": "value", "datavalue": {"value": {"id": value}}},
            "qualifiers": {p: [v] for p, v in qualifiers.items()}}


def when(year, precision=9):
    return {"snaktype": "value", "datavalue": {"value": {"time": f"+{year}-00-00T00:00:00Z", "precision": precision}}}


def dated(year, precision=9, rank="normal", circa=False, **qualifiers):
    out = {"rank": rank, "mainsnak": when(year, precision), "qualifiers": {p: [v] for p, v in qualifiers.items()}}
    if circa:
        out["qualifiers"]["P1480"] = [{"snaktype": "value", "datavalue": {"value": {"id": CIRCA}}}]
    return out


def museum(collections, locations=()):
    return wc.choose_museum({"P195": list(collections), "P276": list(locations)}, PLACES)


# ---------------------------------------------------------------- the three rows found on 2026-12-19

def test_ophelia_is_at_tate_not_at_the_gallery_that_was_walked_first():
    choice = museum([item(NG), item(TATE)], [item(TATE_BRITAIN)])
    assert (choice.name, choice.qid, choice.reason) == ("Tate", TATE, "location")


def test_lady_of_shalott_is_at_tate():
    assert museum([item(TATE), item(NG)], [item(TATE), item(TATE_BRITAIN)]).name == "Tate"


def test_the_astronomer_needs_a_known_date():
    """Wikidata itself says 1664 (one statement, no qualifier), so no choice rule can find the 1668 on the canvas."""
    claims = {"P195": [item(LOUVRE_PAINTINGS, "preferred", P580=when(1982)), item(FUHRERMUSEUM),
                       item(COLLECTING_POINT, P580=when(1945), P582=when(1946))], "P571": [dated(1664)]}
    assert wc.choose_museum(claims, PLACES).name == "Musée du Louvre"
    assert wc.choose_date(claims) == "1664"
    assert wc.date_of("Q544315", claims) == "1668" and wc.date_of("Q1", claims) == "1664"


# ---------------------------------------------------------------- museum rules

def test_ended_and_deprecated_collections_are_not_the_holder():
    assert museum([item(BERLIN, P582=when(1945)), item(MANNHEIM)]).name == "Kunsthalle Mannheim"
    assert museum([item(BERLIN, "deprecated"), item(MANNHEIM)]).name == "Kunsthalle Mannheim"
    unknown_end = item(BERLIN, P582={"snaktype": "somevalue"})
    assert museum([unknown_end, item(MANNHEIM)]).name == "Kunsthalle Mannheim"


def test_an_ended_preferred_statement_gives_way_to_an_open_one():
    assert museum([item(BERLIN, "preferred", P582=when(1945)), item(MANNHEIM)]).name == "Kunsthalle Mannheim"


def test_preferred_rank_wins():
    choice = museum([item(NG), item(TATE, "preferred")], [item(NG)])
    assert (choice.name, choice.reason) == ("Tate", "only")


def test_provenance_only_collections_are_never_the_museum():
    assert museum([item(FUHRERMUSEUM), item(COLLECTING_POINT)]) is None
    assert museum([item(FUHRERMUSEUM), item(MANNHEIM)]).name == "Kunsthalle Mannheim"
    assert museum([]) is None


def test_a_museum_beats_the_state_collection_that_owns_the_work():
    choice = museum([item(RCE), item(RIJKS)])
    assert (choice.name, choice.reason) == ("Rijksmuseum", "museum_over_owner")
    assert museum([item(RCE)]).name == "Cultural Heritage Agency of the Netherlands Art Collection"


def test_names_that_only_sound_like_a_museum():
    places = {**PLACES, "Q7": wc.Place("Q7", "Johnny Van Haeften Gallery"),
              "Q8": wc.Place("Q8", "Musées Nationaux Récupération"), "Q812285": wc.Place("Q812285", "x")}
    assert wc.choose_museum({"P195": [item("Q7"), item(MANNHEIM)]}, places).name == "Kunsthalle Mannheim"   # a dealer
    assert wc.choose_museum({"P195": [item("Q7")]}, places) is None
    assert wc.kind(places["Q8"]) == 2 and wc.kind(places["Q812285"]) == 0


def test_a_department_or_a_room_points_to_its_museum():
    assert museum([item(LOUVRE_PAINTINGS)]).name == "Musée du Louvre"
    assert museum([item(ORSAY), item(LOUVRE_PAINTINGS)], [item(PARIS_ROOM)]).name == "Musée du Louvre"


def test_an_ended_location_is_not_evidence_and_a_later_start_settles_nothing():
    choice = museum([item(NG, P580=when(1894)), item(TATE, P580=when(1954))], [item(NG, P582=when(1954))])
    assert choice.reason == "ambiguous"


def test_two_equal_holders_without_evidence_are_reported_as_unsure():
    choice = museum([item(NG), item(TATE)])
    assert choice.reason == "ambiguous" and set(choice.others) | {choice.qid} == {NG, TATE}


def test_an_unlabelled_collection_is_not_shown():
    assert wc.choose_museum({"P195": [item("Q999")]}, {"Q999": wc.Place("Q999", "")}) is None


def test_a_part_of_loop_ends():
    places = {"Q1": wc.Place("Q1", "A Museum", ("Q2",)), "Q2": wc.Place("Q2", "B Museum", ("Q1",))}
    assert wc.related("Q1", "Q2", places) and not wc.related("Q1", "Q3", places)


# ---------------------------------------------------------------- dates

@pytest.mark.parametrize(("statements", "expected"), [
    ([dated(1650, 11)], "1650"), ([dated(1650)], "1650"), ([dated(1650, 8)], "1650s"),
    ([dated(1700, 7)], "17th century"), ([dated(1650, 7)], "17th century"), ([dated(1601, 7)], "17th century"),
    ([dated(2001, 7)], "21st century"), ([dated(1785, 6)], ""), ([], ""),
    ([dated(1650, circa=True)], "c. 1650"), ([dated(1650, 8, circa=True)], "1650s"),
    ([dated(1626, P1319=when(1626), P1326=when(1628))], "1626-1628"),
    ([dated(1548, P1319=when(1548), P1326=when(1548))], "1548"),
    ([dated(1808, P1326=when(1812))], "1808-1812"),
    ([dated(1907, 8, P1319=when(1907), P1326=when(1908))], "1907-1908"),
    ([dated(1730, 7, circa=True, P1319=when(1728), P1326=when(1732))], "c. 1728-1732"),
    ([dated(1785, 6, P1319=when(1780), P1326=when(1790))], "1780-1790"),
    # start / end time on the statement say the same as earliest / latest date
    ([dated(1620, 8, P580=when(1625), P582=when(1626))], "1625-1626"),
    # a bound that is itself only a century says nothing about the year
    ([dated(1650, 7, P1319=when(1600, 7), P1326=when(1700, 7))], "17th century"),
    # several statements
    ([dated(1634), dated(1635)], "1634-1635"), ([dated(1640), dated(1642, circa=True)], "c. 1640-1642"),
    ([dated(1650), dated(1700, 7)], "1650"), ([dated(1655), dated(1650, 8)], "1655"),
    ([dated(1650, 8), dated(1675, 8)], ""), ([dated(1650), dated(1750, 7)], ""),
    ([dated(1650, rank="deprecated"), dated(1660)], "1660"), ([dated(1650), dated(1660, rank="preferred")], "1660")])
def test_date_is_only_as_firm_as_the_statements(statements, expected):
    assert wc.choose_date({"P571": statements}) == expected


def test_unknown_and_bce_dates_are_left_out():
    assert wc.choose_date({"P571": [{"rank": "normal", "mainsnak": {"snaktype": "somevalue"}}]}) == ""
    bce = dated(1650)
    bce["mainsnak"]["datavalue"]["value"]["time"] = "-0450-00-00T00:00:00Z"
    assert wc.choose_date({"P571": [bce]}) == ""


# ---------------------------------------------------------------- reading

def test_read_claims_batches_and_follows_parents():
    entities = {
        "Q10": {"id": "Q10", "claims": {"P195": [item(NG), item(TATE)], "P276": [item(TATE_BRITAIN)], "P571": [dated(1851)]}},
        NG: {"id": NG, "labels": {"en": {"value": "National Gallery"}}, "claims": {}},
        TATE: {"id": TATE, "labels": {"mul": {"value": "Tate"}}, "claims": {}},
        TATE_BRITAIN: {"id": TATE_BRITAIN, "labels": {"en": {"value": "Tate Britain"}}, "claims": {"P361": [item(TATE)]}}}
    asked = []

    def ask(params):
        asked.append(params)
        return {"entities": {q: entities.get(q, {"id": q, "missing": ""}) for q in params["ids"].split("|")}}

    claims, places = wc.read_claims(["Q10", "Q11"], ask), {}
    assert set(claims) == {"Q10"}   # a deleted item has no statements to trust
    wc.read_places(claims.values(), ask, places)
    assert wc.choose_museum(claims["Q10"], places).name == "Tate"
    assert places[TATE].label == "Tate"   # the language-neutral label counts when there is no English one
    before = len(asked)
    wc.read_places(claims.values(), ask, places)
    assert len(asked) == before   # known places are not asked again
    wc.read_claims([f"Q{i}" for i in range(1, 121)], ask)
    assert [len(p["ids"].split("|")) for p in asked[before:]] == [50, 50, 20]


def test_importers_leave_out_works_also_held_by_a_museum_that_bars_publishing():
    entities = {"Q10": {"claims": {"P195": [item(RIJKS), item("Q221092")], "P276": [item(RIJKS)]}},
                "Q11": {"claims": {"P195": [item(RIJKS), item("Q221092", P582=when(1800))]}},
                RIJKS: {"labels": {"en": {"value": "Rijksmuseum"}}}, "Q221092": {"labels": {"en": {"value": "Mauritshuis"}}}}
    facts = wc.museums_and_dates(["Q10", "Q11"], lambda p: {"entities": {q: entities[q] for q in p["ids"].split("|")}}, {})
    assert {q: choice.name for q, (choice, _) in facts.items()} == {"Q11": "Rijksmuseum"}


def test_legacy_builder_takes_museum_and_date_from_the_statements():
    from scripts.build_artwork_library import WIKIDATA_MUSEUM_COLLECTIONS, apply_wikidata_claims

    entities = {
        "Q10": {"claims": {"P195": [item(NG), item(TATE)], "P276": [item(TATE)], "P571": [dated(1850, 7)]}},
        "Q11": {"claims": {"P195": [item(NG), item(TATE)]}},   # nothing says which one holds it
        NG: {"labels": {"en": {"value": "National Gallery"}}}, TATE: {"labels": {"en": {"value": "Tate"}}}}

    class Session:
        status = 200

        def get(self, url, params=None, **_):
            answer = {"entities": {q: entities[q] for q in params["ids"].split("|")}}
            return type("R", (), {"status_code": self.status, "json": lambda self: answer})()

    rows = [{"source_object_id": q, "museum_name": "", "creation_date": "", "subjects_json": json.dumps(["Romanticism"])}
            for q in ("Q10", "Q11")]
    [row] = apply_wikidata_claims(rows, session=Session(), sleep=lambda s: None)
    assert (row["museum_name"], row["creation_date"]) == ("Tate", "19th century")
    assert json.loads(row["subjects_json"]) == ["Tate", "Romanticism"]
    refused = Session()
    refused.status = 429
    assert apply_wikidata_claims(rows, session=refused, sleep=lambda s: None) == []
    assert "Q430682" in WIKIDATA_MUSEUM_COLLECTIONS and "Q309026" not in WIKIDATA_MUSEUM_COLLECTIONS
