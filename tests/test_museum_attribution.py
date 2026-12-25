"""A work "After Raphael" must never be stored, matched or published as a Raphael."""

from __future__ import annotations

import json

import pytest
import requests

from src import artwork_enrichment as ae
from src import library_collection as lc
from src import library_promotion as lp
from src.curatorial_selector import matches_artist_criteria
from src.library_collectors import normalize_aic, normalize_cleveland, normalize_met
from src.museum_attribution import attribution_gaps, is_not_original, museum_qualifier, qualified_name


@pytest.mark.parametrize("display, stored, credited", [
    ("After Raffaello Sanzio, called Raphael\nItalian, 1483-1520", "Raphael", "After Raphael"),
    ("School of Rembrandt van Rijn", "Rembrandt van Rijn", "School of Rembrandt van Rijn"),
    ("Domenichino, after", "Domenichino", "After Domenichino"),
    ("John Leech (or possibly after)", "John Leech", "Possibly after John Leech"),
    ("Possbily after Giuseppe Passeri", "Giuseppe Passeri", "Possibly after Giuseppe Passeri"),
    ("Atributed to William Hackwood (English, died 1839)", "William Hackwood", "Attributed to William Hackwood"),
    ("Georgina Cowper, attributed", "Georgina Cowper", "Attributed to Georgina Cowper"),
    ("Possibly Giovanni Antonio Guardi (Italian, 1699-1760)", "Giovanni Antonio Guardi", "Possibly Giovanni Antonio Guardi"),
    ("Possibly follower of Pier Francesco Mola", "Follower of Pier Francesco Mola", "Follower of Pier Francesco Mola"),
    # The museum names the artist without a limit: life dates, a second line, a school's own name.
    ("Giulio Bonasone (Italian, c. 1510\u2013after 1576)", "Giulio Bonasone", "Giulio Bonasone"),
    ("Jan Saenredam (Dutch, 1565-1607)\nafter Hendrick Goltzius", "Jan Saenredam", "Jan Saenredam"),
    ("Utagawa School", "Utagawa School", "Utagawa School"),
    ("Artist unknown, possibly Benjamin Mulock", "Unknown", "Unknown"),
    ("Master of the Die", "Master of the Die", "Master of the Die"),
])
def test_aic_keeps_the_words_in_front_of_the_name(display: str, stored: str, credited: str) -> None:
    item = {"id": 1, "is_public_domain": True, "image_id": "x", "title": "T", "artist_title": stored, "artist_display": display}
    assert normalize_aic(item).row["artist_name"] == credited


@pytest.mark.parametrize("qualifier, credited", [
    ("follower of", "Follower of Peter Paul Rubens"), ("cast after a model by", "Cast after a model by Peter Paul Rubens"),
    ("possibly by", "Possibly by Peter Paul Rubens"), ("and", "Peter Paul Rubens"), (None, "Peter Paul Rubens"),
])
def test_cleveland_keeps_the_qualifier_field(qualifier: str | None, credited: str) -> None:
    item = {"id": 1, "share_license_status": "CC0", "title": "T", "images": {"web": {"url": "https://x/a.jpg"}},
            "creators": [{"description": "Peter Paul Rubens (Flemish, 1577\u20131640)", "qualifier": qualifier}]}
    assert normalize_cleveland(item).row["artist_name"] == credited


def test_met_keeps_the_artist_prefix() -> None:
    item = {"objectID": 1, "isPublicDomain": True, "primaryImage": "https://x/a.jpg", "title": "T",
            "artistDisplayName": "Dieric Bouts", "artistPrefix": "Copy after"}
    assert normalize_met(item).row["artist_name"] == "Copy after Dieric Bouts"
    assert normalize_met({**item, "artistPrefix": "Designed by"}).row["artist_name"] == "Dieric Bouts"


def test_a_name_that_lost_its_limit_is_found() -> None:
    row = {"museum_code": "aic", "artist_name": "Raphael", "title": "Psyche", "classification": "Drawing"}
    record = {"artist_display": "After Raffaello Sanzio, called Raphael"}
    assert attribution_gaps(row, record) == ["attribution_lost:after"]
    assert attribution_gaps({**row, "artist_name": "After Raphael"}, record) == []
    assert attribution_gaps(row, {"artist_display": "Raphael"}) == []
    assert attribution_gaps(row, None) == ["attribution_unchecked"]  # no record, no claim
    assert attribution_gaps({**row, "museum_code": "nga"}, None) == []  # NGA states it in the name we store
    # A record fetched without the field that states it is no answer either.
    for museum in ("aic", "met", "cleveland"):
        assert museum_qualifier(museum, {"id": 1, "title": "T"}) is None
    assert museum_qualifier("aic", {"artist_display": ""}) == museum_qualifier("met", {"artistPrefix": ""}) == ""
    # Cleveland's open-access CSV has no qualifier: the record cannot tell.
    assert museum_qualifier("cleveland", {"creators": [{"description": "Rubens"}]}) is None
    assert museum_qualifier("cleveland", {"creators": []}) == ""
    assert qualified_name("Unknown Artist", "after") == "Unknown Artist"


@pytest.mark.parametrize("artist, title, kind, held", [
    ("Forger in the manner of Auguste Rodin", "Nude Kneeling", "Drawings", True),
    ("Imitator of Pier Leone Ghezzi", "Portrait", "Drawings, Fakes and Forgeries", True),
    ("Egypt", "Bust of Nefertete", "Reproductions, Sculpture", True),
    ("Costa Rica", "Reproduction of Standing Female Figure", "Ceramics", True),
    ("Spurious signature and seal of Kano Tsunenobu", "God of Longevity", "Paintings", True),
    ("Honor\u00e9 Daumier", "Blacksmith (Le forgeron)", "Print", False),
    ("James Barry", "A Satyr and a Bacchante (Allegory of Reproduction)", "Print", False),
])
def test_forgeries_and_reproductions_are_no_originals(artist: str, title: str, kind: str, held: bool) -> None:
    assert is_not_original({"artist_name": artist, "title": title, "classification": kind}) is held


@pytest.mark.parametrize("name", ["Forger in the manner of Auguste Rodin", "Spurious signature and seal of Auguste Rodin",
                                  "Possibly Auguste Rodin", "Probably by Auguste Rodin", "Copy after Auguste Rodin",
                                  "Cast after a model by Auguste Rodin", "In the style of Auguste Rodin"])
def test_a_topic_about_an_artist_does_not_take_these(name: str) -> None:
    assert not matches_artist_criteria(name, "Auguste Rodin")
    assert matches_artist_criteria("Auguste Rodin", "Auguste Rodin")


# ----------------------------------------------------------------------------- verify and promote

_OK = {"ok": True, "reason": "ok", "bytes": 1, "width": 3000, "height": 2000}


@pytest.fixture()
def conn(tmp_path):
    c = lc.open_library(tmp_path / "lib.sqlite3")
    yield c
    c.close()


def _add(conn, cid: str, artist: str, record: dict, *, collected: bool = True) -> None:
    museum, oid = cid.split("_")
    conn.execute(
        "INSERT INTO normalized_artworks (canonical_id, source_object_id, museum_name, museum_code, title, artist_name, "
        "creation_date, classification, artistic_technique_json, subjects_json, work_copyright_status, image_url, "
        "image_license, rights_state, curator_score, archive_tier) VALUES (?, ?, 'M', ?, ?, ?, '1600', 'Painting', '[]', "
        "'[]', 'public_domain', 'https://api.nga.gov/x.jpg', 'CC0-1.0', 'verified_open_usable', 85, 'research_only')",
        (cid, oid, museum, f"Work {cid}", artist))
    ae.store_raw(conn, cid, f"museum:{museum}", status="ok", payload=record)
    if collected:
        conn.execute("INSERT INTO collection_items (canonical_id, museum_code, stream, run_id, art_type, quality_class, "
                     "collected_at) VALUES (?, ?, 's', 'r0', 'painting', 'research_ready', '2026-12-11')", (cid, museum))
    conn.commit()


def _verify(conn, ask=None, **kw) -> dict:
    return lc.verify(conn, limit=20, with_wikidata=False, probe=lambda url: _OK, sleep=lambda s: None, ask_creators=ask, **kw)


def _verdicts(conn) -> dict:
    return {cid: (status, json.loads(reasons or "[]")) for cid, status, reasons in conn.execute(
        "SELECT canonical_id, verify_status, verify_reasons_json FROM collection_items")}


def test_verify_holds_a_collected_work_whose_limit_was_lost(conn) -> None:
    _add(conn, "aic_1", "Raphael", {"artist_display": "After Raffaello Sanzio, called Raphael"})
    _add(conn, "aic_2", "Raphael", {"artist_display": "Raffaello Sanzio, called Raphael"})
    _add(conn, "mia_3", "Forger in the manner of Auguste Rodin", {})
    _verify(conn)
    assert _verdicts(conn) == {"aic_1": ("needs_verification", ["attribution_lost:after"]), "aic_2": ("publish_ready", []),
                               "mia_3": ("needs_verification", ["not_an_original"])}


def test_verify_asks_cleveland_when_its_csv_record_cannot_tell(conn) -> None:
    csv_record = {"title": "T", "creators": [{"description": "Peter Paul Rubens (Flemish, 1577\u20131640), artist"}]}
    for n in (1, 2, 3):
        _add(conn, f"cleveland_{n}", "Peter Paul Rubens", csv_record)
    _add(conn, "cleveland_4", "Peter Paul Rubens", {"creators": [{"description": "Peter Paul Rubens", "qualifier": None}]})
    asked = []
    answers = {"1": [{"description": "Peter Paul Rubens", "qualifier": "follower of"}],
               "2": [{"description": "Peter Paul Rubens", "qualifier": None}], "3": None}  # 3: no longer listed
    _verify(conn, lambda oid: asked.append(oid) or answers[oid])
    assert sorted(asked) == ["1", "2", "3"]
    assert _verdicts(conn) == {
        "cleveland_1": ("needs_verification", ["attribution_lost:follower of"]), "cleveland_2": ("publish_ready", []),
        "cleveland_3": ("needs_verification", ["attribution_unchecked"]), "cleveland_4": ("publish_ready", [])}
    assert lc.museum_record(conn, "cleveland_1", "cleveland") == {**csv_record, "creators": answers["1"]}  # kept for later


def test_a_silent_cleveland_leaves_its_works_waiting(conn) -> None:
    for n in range(1, 8):
        _add(conn, f"cleveland_{n}", "Rubens", {"creators": [{"description": "Rubens"}]})
    _add(conn, "nga_1", "Rubens", {})
    asked = []

    def ask(oid: str):
        asked.append(oid)
        raise requests.ConnectionError("down")

    out = _verify(conn, ask, max_host_failures=3)
    assert len(asked) == 3 and out["skipped_creators_unanswered"] == 4
    verdicts = _verdicts(conn)
    assert verdicts.pop("nga_1")[0] == "publish_ready" and {v[0] for v in verdicts.values()} == {None}


def test_promote_holds_such_a_work_without_a_verdict(conn) -> None:
    record = {"artist_display": "School of Rembrandt van Rijn"}
    _add(conn, "aic_1", "Rembrandt van Rijn", record, collected=False)
    out = lp.promote(conn, phases=("museums",), limit=10, probe=lambda url: _OK, sleep=lambda s: None)
    assert (out["checked"], out["stats"]["held:attribution_lost"]) == (0, 1)
    conn.execute("UPDATE normalized_artworks SET artist_name='School of Rembrandt van Rijn'")
    conn.commit()
    assert lp.promote(conn, phases=("museums",), limit=10, probe=lambda url: _OK, sleep=lambda s: None)["promoted"] == 1


def test_a_date_in_words_does_not_let_a_copy_through(conn) -> None:
    """aic_3697: only the missing year held this copy back before a century counted as a date."""
    _add(conn, "aic_1", "Raphael", {"artist_display": "After Raffaello Sanzio, called Raphael"})
    _add(conn, "aic_2", "Raphael", {"artist_display": "Raffaello Sanzio, called Raphael"})
    conn.execute("UPDATE normalized_artworks SET creation_date='18th century'")
    conn.execute("UPDATE collection_items SET quality_class='needs_verification', reasons_json='[\"date_missing\"]'")
    conn.commit()
    _verify(conn)
    assert _verdicts(conn) == {"aic_1": ("needs_verification", ["attribution_lost:after"]), "aic_2": ("publish_ready", [])}
    # The class speaks of the metadata, which is complete for both; the verdict carries the lost words.
    assert set(conn.execute("SELECT quality_class, reasons_json FROM collection_items")) == {("research_ready", "[]")}
