"""Dry run and write step of scripts/audit_wikidata_museums.py."""

from __future__ import annotations

import json
import sqlite3

import pytest

from scripts import audit_wikidata_museums as audit
from scripts.build_artwork_library import FTS_REBUILD_SQL, init_db
from src import wikidata_claims as wc
from src.artwork_enrichment import register_sql_functions
from tests.test_wikidata_claims import BERLIN, MANNHEIM, NG, PLACES, RCE, RIJKS, TATE, TATE_BRITAIN, dated, item, when

MAURITSHUIS = "Q221092"
ALL = {**PLACES, MAURITSHUIS: wc.Place(MAURITSHUIS, "Mauritshuis")}


def judge(museum, collections, locations=()):
    return audit.judge(museum, {"P195": list(collections), "P276": list(locations)}, ALL, audit.names_to_items(ALL))


@pytest.mark.parametrize(("museum", "collections", "locations", "expected"), [
    ("National Gallery, London", [item(NG), item(TATE)], [item(TATE_BRITAIN)], ("change", "Tate", "location")),
    ("National Gallery, London", [item(NG)], [], ("same", "", "only")),
    ("National Gallery", [item(NG)], [], ("same", "", "only")),   # the item's own label is not a mistake
    ("Tate Britain", [item(TATE)], [], ("rename", "Tate", "only")),
    ("Tate Britain", [item(TATE)], [item(TATE_BRITAIN)], ("same", "", "only")),
    ("Gemäldegalerie, Berlin", [item(BERLIN, P582=when(1945)), item(MANNHEIM)], [],
     ("change", "Kunsthalle Mannheim", "row_museum_not_current")),
    ("Rijksmuseum", [item(RIJKS), item(MAURITSHUIS)], [item(MAURITSHUIS)],
     ("exclude", "Mauritshuis", "never_published_museum")),
    # choosing the other museum, or correcting the row's, must not hide the one that bars publishing
    ("Rijksmuseum", [item(RIJKS), item(MAURITSHUIS)], [item(RIJKS)], ("exclude", "Mauritshuis", "never_published_museum")),
    ("Mauritshuis", [item(RIJKS)], [], ("exclude", "Mauritshuis", "never_published_museum")),
    ("National Gallery, London", [item(NG), item(TATE)], [], ("review", "", "several_museums")),
    ("Rijksmuseum", [item(RIJKS), item(MANNHEIM)], [item(MANNHEIM)],   # on deposit: both are right
     ("review", "Kunsthalle Mannheim", "located_at_another_museum")),
    ("Cultural Heritage Agency of the Netherlands Art Collection", [item(RCE), item(RIJKS)], [item(RIJKS)],
     ("change", "Rijksmuseum", "location")),
    ("Rijksmuseum", [item(RCE)], [], ("review", "Cultural Heritage Agency of the Netherlands Art Collection",
                                      "not_clearly_a_museum")),
    ("Rijksmuseum", [], [], ("review", "", "no_current_museum"))])
def test_one_verdict_per_row(museum, collections, locations, expected):
    assert judge(museum, collections, locations) == expected


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "library.sqlite3"
    conn = init_db(path)
    register_sql_functions(conn)
    for cid, museum, date in (("wikidata_Q10", "National Gallery, London", "1851"),
                              ("wikidata_Q11", "Rijksmuseum", "1700")):
        conn.execute("INSERT INTO normalized_artworks (canonical_id, museum_code, source_object_id, museum_name, title, "
                     "artist_name, creation_date, artistic_technique_json, subjects_json, image_url, rights_state, "
                     "work_copyright_status, image_license, archive_tier) VALUES (?, 'wikidata', ?, ?, 'Ophelia', 'Millais', "
                     "?, '[]', ?, 'u', 'r', 'w', 'PDM-1.0', 'publish_ready')",
                     (cid, cid.split("_")[1], museum, date, json.dumps([museum, "Romanticism"])))
    conn.commit()
    conn.executescript(FTS_REBUILD_SQL)
    yield path, conn
    conn.close()


def test_audit_lists_waiting_work_and_apply_writes_only_the_approved_rows(library, tmp_path):
    path, conn = library
    rows = audit.select_rows(conn, ["publish_ready"])
    claims = {"Q10": {"P195": [item(NG), item(TATE)], "P276": [item(TATE)], "P571": [dated(1851)]},
              "Q11": {"P195": [item(RIJKS)], "P571": [dated(1700, 7)]}}
    results = audit.audit(rows, claims, ALL)
    assert [(r["verdict"], r["new_museum"], r["wikidata_date"]) for r in results] == [
        ("change", "Tate", "1851"), ("same", "", "17th century")]

    queue, specs = tmp_path / "queue.json", tmp_path / "specs"
    (specs / "auto").mkdir(parents=True)
    (specs / "auto" / "millais-01.json").write_text(json.dumps({"works": ["wikidata_Q10"]}))
    cover = {"publication_metadata": {"studio_package_id": "pkg-1", "cover_artwork": {"id": "wikidata_Q10"}}}
    queue.write_text(json.dumps({"packages": [{"id": "a", "state": "READY", "content": cover},
                                              {"id": "b", "state": "CONSUMED", "content": cover}]}))
    report = audit.report(results, audit.waiting_hits(results, queue, specs))
    assert report["verdicts"] == {"change": 1, "same": 1} and report["date_differs"] == 1
    assert [h["studio_package"] for h in report["waiting"]["queue"]] == ["pkg-1"]
    assert [h["spec"] for h in report["waiting"]["specs"]] == ["auto/millais-01.json"]

    results.append({**results[0], "canonical_id": "wikidata_Q11"})   # the row no longer says what the audit saw
    assert audit.apply(conn, results, ["museum"]) == {"museum": {"written": 1, "skipped_changed_rows": 1}}
    assert conn.execute("SELECT museum_name, subjects_json, creation_date FROM normalized_artworks "
                        "WHERE canonical_id = 'wikidata_Q10'").fetchone() == ("Tate", '["Tate", "Romanticism"]', "1851")
    assert conn.execute("SELECT previous_museum_name, new_museum_name FROM wikidata_museum_correction").fetchall() == [
        ("National Gallery, London", "Tate")]
    assert conn.execute("SELECT canonical_id FROM artworks_fts WHERE artworks_fts MATCH 'museum_name:Tate'").fetchall() == [
        ("wikidata_Q10",)]
    assert audit.apply(conn, results, ["museum"])["museum"]["written"] == 0   # a second run changes nothing
    copy = audit.backup(path)
    assert sqlite3.connect(copy).execute("SELECT COUNT(*) FROM normalized_artworks").fetchone() == (2,)


def test_exclusion_closes_the_row_and_names_the_barred_museum(library):
    _, conn = library
    claims = {"Q11": {"P195": [item(RIJKS), item(MAURITSHUIS)]}, "Q10": {"P195": [item(NG)]}}
    results = audit.audit(audit.select_rows(conn, ["publish_ready"]), claims, ALL)
    assert audit.apply(conn, results, ["museum"])["museum"]["written"] == 0   # never part of the museum corrections
    assert audit.apply(conn, results, ["exclude"])["exclude"]["written"] == 1
    assert conn.execute("SELECT canonical_id, museum_name, rights_state FROM normalized_artworks "
                        "WHERE archive_tier = 'licence_excluded'").fetchall() == [
        ("wikidata_Q11", "Mauritshuis", "licence_not_open")]
    assert conn.execute("SELECT previous_museum_name, previous_archive_tier FROM wikidata_museum_correction").fetchall() == [
        ("Rijksmuseum", "publish_ready")]


def test_dates_are_written_only_when_asked_and_never_emptied(library):
    _, conn = library
    claims = {"Q10": {"P195": [item(NG)]}, "Q11": {"P195": [item(RIJKS)], "P571": [dated(1700, 7)]}}
    results = audit.audit(audit.select_rows(conn, ["publish_ready"]), claims, ALL)

    def dates():
        return conn.execute("SELECT creation_date, century FROM normalized_artworks ORDER BY canonical_id").fetchall()

    audit.apply(conn, results, ["museum"])
    assert [d for d, _ in dates()] == ["1851", "1700"]
    assert audit.apply(conn, results, ["date"]) == {"date": {"written": 1, "skipped_changed_rows": 0}}
    assert dates() == [("1851", None), ("17th century", 17)]   # Q10: Wikidata has no date, the row keeps its own
    later = [{**results[1], "date": "17th century", "wikidata_date": "1650-1700"}]
    audit.apply(conn, later, ["date"])
    assert conn.execute("SELECT previous_creation_date, new_creation_date FROM wikidata_date_correction").fetchall() == [
        ("1700", "1650-1700")]


def test_a_stopped_read_continues_from_the_saved_statements(tmp_path):
    asked = []

    def ask(params):
        asked.append(params["ids"])
        return {"entities": {q: {"claims": {"P195": [item(NG)], "P18": ["not kept"]}} for q in params["ids"].split("|")
                             if q != "Q2"}}

    path = tmp_path / "claims.jsonl"
    assert audit.read_statements(["Q1", "Q2"], path, ask)["Q2"] == {"P195": [], "P276": [], "P571": []}
    claims = audit.read_statements(["Q1", "Q2", "Q3"], path, ask)
    assert asked == ["Q1|Q2", "Q3"] and set(claims["Q1"]) == {"P195", "P276", "P571"}


def test_a_refusal_is_waited_out_and_then_stops_the_run():
    class Session:
        def __init__(self, statuses): self.statuses = statuses
        def get(self, url, params=None, timeout=None):
            status = self.statuses.pop(0)
            return type("R", (), {"status_code": status, "headers": {"Retry-After": "40"},
                                  "json": lambda self: {"entities": {}}})()

    slept = []
    assert audit.polite_ask(Session([429, 200]), slept.append)({"ids": "Q1"}) == {"entities": {}}
    assert 40.0 in slept
    with pytest.raises(SystemExit, match="HTTP 429"):
        audit.polite_ask(Session([429] * 9), lambda s: None)({"ids": "Q1"})
