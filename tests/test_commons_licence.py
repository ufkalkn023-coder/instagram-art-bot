"""Commons file licence for Wikidata rows: classification, API parsing, promotion gate, collector, backfill."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest

from src import commons_licence as cl
from src import library_collection as lc
from src import library_promotion as lp
from src.wikidata_claims import MuseumChoice


def _info(licence="pd", short="Public domain", copyrighted="False", **extra):
    fields = {"License": licence, "LicenseShortName": short, "Copyrighted": copyrighted, **extra}
    return {"extmetadata": {k: {"value": v} for k, v in fields.items() if v is not None}}


# ----------------------------------------------------------------------------- classification

@pytest.mark.parametrize(("info", "verdict", "licence"), [
    (_info(), "ok", "PDM-1.0"),
    # Commons reports Copyrighted=True for every CC0 file (a waiver); that is not a contradiction.
    (_info("cc0", "CC0", "True", LicenseUrl="http://creativecommons.org/publicdomain/zero/1.0/deed.en"), "ok", "CC0-1.0"),
    (_info("pd", "Public domain", "True"), "no", "contradictory"),
    (_info("cc-by-4.0", "CC BY 4.0", "True"), "credit", "CC-BY-4.0"),
    (_info("cc-by-2.0", "CC BY 2.0", "True"), "credit", "CC-BY-2.0"),
    (_info("cc-by-sa-3.0", "CC BY-SA 3.0", "True"), "no", "CC-BY-SA-3.0"),
    (_info("cc-by-sa-3.0-de", "CC BY-SA 3.0 de", "True"), "no", "CC-BY-SA-3.0-DE"),
    (_info("cc-by-nc-2.0", "CC BY-NC 2.0", "True"), "no", "CC-BY-NC-2.0"),
    (_info("gfdl", "GFDL", "True"), "no", "GFDL"),
    (_info(None, None, None), "no", "unknown"),
    (None, "missing", "unknown"),
])
def test_file_licence_follows_the_shared_rules(info, verdict, licence):
    fl = cl.file_licence(info)
    assert (fl.verdict, fl.licence) == (verdict, licence)
    assert fl.publishable is (verdict == "ok")


def test_never_sources_are_refused_whatever_the_file_says():
    assert cl.file_licence(_info(), museum_name="Mauritshuis").verdict == "no"
    credit = cl.file_licence(_info(Credit='<a href="https://collections.vam.ac.uk/item/O1">V&amp;A</a>'))
    assert credit.verdict == "no" and any(n.startswith("never_source:") for n in credit.notes)
    assert cl.file_licence(_info(), museum_name="Rijksmuseum").verdict == "ok"


def test_restrictions_are_kept_as_a_note():
    fl = cl.file_licence(_info(Restrictions="personality"))
    assert fl.verdict == "ok" and "restrictions:personality" in fl.notes


def test_licence_rights_for_new_rows():
    assert cl.licence_rights(cl.file_licence(_info())) == {
        "rights_state": "verified_open_usable", "work_copyright_status": "public_domain", "image_license": "PDM-1.0"}
    by = cl.licence_rights(cl.file_licence(_info("cc-by-4.0", "CC BY 4.0", "True")))
    assert by["rights_state"] == "attribution_required" and by["image_license"] == "CC-BY-4.0"
    assert cl.licence_rights(cl.MISSING)["rights_state"] == "licence_unconfirmed"


# ----------------------------------------------------------------------------- MediaWiki API

def test_imageinfo_params_ask_only_for_licence_fields():
    params = cl.imageinfo_params(["File:A.jpg", "File:B.jpg"], size=True)
    assert params["titles"] == "File:A.jpg|File:B.jpg"
    assert params["iiprop"] == "extmetadata|size|mime"
    assert set(params["iiextmetadatafilter"].split("|")) == set(cl.EXTMETADATA_FIELDS)
    assert "@" not in cl.USER_AGENT   # no personal contact details


def test_parse_imageinfo_follows_normalized_titles_and_redirects():
    payload = {"query": {
        "normalized": [{"from": "File:A_b.jpg", "to": "File:A b.jpg"}],
        "redirects": [{"from": "File:A b.jpg", "to": "File:A c.jpg"}],
        "pages": [{"title": "File:A c.jpg", "imageinfo": [_info()]},
                  {"title": "File:Gone.jpg", "missing": True}],
    }}
    out = cl.parse_imageinfo(payload, ["File:A_b.jpg", "File:Gone.jpg"])
    assert out["File:A_b.jpg"]["extmetadata"]["License"]["value"] == "pd"
    assert out["File:Gone.jpg"] is None


def test_commons_title_reads_filepath_urls():
    url = f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote('Retrato_de niña.jpg')}?width=1600"
    assert cl.commons_title(url) == "File:Retrato de niña.jpg"
    assert cl.commons_title("https://api.nga.gov/iiif/x/full/full/0/default.jpg") is None


# ----------------------------------------------------------------------------- library rows

@pytest.fixture()
def conn(tmp_path):
    c = lc.open_library(tmp_path / "lib.sqlite3")
    lp.ensure_promotion_schema(c)
    yield c
    c.close()


def _wd_url(name):
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(name)}?width=1600"


def _add(conn, cid, *, tier="publish_ready", museum_name="Museo del Prado", name=None):
    conn.execute(
        "INSERT INTO normalized_artworks (canonical_id, source_object_id, museum_code, museum_name, title, artist_name, "
        "creation_date, classification, artistic_technique_json, subjects_json, image_url, image_license, rights_state, "
        "work_copyright_status, curator_score, archive_tier, dedup_key) "
        "VALUES (?, ?, 'wikidata', ?, ?, 'Francisco de Goya', '1800', 'Painting', '[]', '[]', ?, 'PDM-1.0', "
        "'verified_open_usable', 'public_domain', 85.0, ?, ?)",
        (cid, cid.split("_", 1)[1], museum_name, f"Work {cid}", _wd_url(name or f"{cid}.jpg"), tier, f"goya::{cid}"))
    conn.commit()


def _row(conn, cid):
    return conn.execute("SELECT archive_tier, image_license, rights_state FROM normalized_artworks "
                        "WHERE canonical_id = ?", (cid,)).fetchone()


@pytest.mark.parametrize(("tier", "verdict", "new_tier"), [
    ("publish_ready", "ok", "publish_ready"),
    ("publish_ready", "credit", "research_only"),
    ("research_only", "credit", "research_only"),
    ("publish_ready", "no", "licence_excluded"),
    ("duplicate_shadow", "no", "licence_excluded"),
    ("publish_ready", "missing", "broken_image"),
    ("low_quality_excluded", "missing", "low_quality_excluded"),
])
def test_demoted_tier(tier, verdict, new_tier):
    assert cl.demoted_tier(tier, verdict) == new_tier


def test_apply_to_row_records_previous_values(conn):
    _add(conn, "wikidata_Q1")
    _add(conn, "wikidata_Q2")
    _add(conn, "wikidata_Q3")
    with conn:
        assert cl.apply_to_row(conn, "wikidata_Q1", "File:a.jpg", cl.file_licence(_info("cc0", "CC0", "True"))) == "kept"
        assert cl.apply_to_row(conn, "wikidata_Q2", "File:b.jpg",
                               cl.file_licence(_info("cc-by-sa-4.0", "CC BY-SA 4.0", "True"))) \
            == "publish_ready->licence_excluded"
        cl.apply_to_row(conn, "wikidata_Q3", "File:c.jpg", cl.file_licence(_info("cc-by-4.0", "CC BY 4.0", "True")))
    assert _row(conn, "wikidata_Q1") == ("publish_ready", "CC0-1.0", "verified_open_usable")
    assert _row(conn, "wikidata_Q2") == ("licence_excluded", "CC-BY-SA-4.0", "licence_not_open")
    assert _row(conn, "wikidata_Q3") == ("research_only", "CC-BY-4.0", "attribution_required")
    prev = conn.execute("SELECT verdict, licence, previous_archive_tier, previous_image_license, previous_rights_state "
                        "FROM commons_licence_check WHERE canonical_id = 'wikidata_Q2'").fetchone()
    assert prev == ("no", "CC-BY-SA-4.0", "publish_ready", "PDM-1.0", "verified_open_usable")


# ----------------------------------------------------------------------------- promotion gate

def test_wikidata_phase_promotes_only_files_that_state_an_open_licence(conn):
    files = {"wikidata_Q10": _info("cc0", "CC0", "True"), "wikidata_Q11": _info("cc-by-sa-4.0", "CC BY-SA 4.0", "True"),
             "wikidata_Q12": _info("cc-by-4.0", "CC BY 4.0", "True"), "wikidata_Q13": _info()}
    for cid in files:
        _add(conn, cid, tier="research_only", museum_name="Mauritshuis" if cid == "wikidata_Q13" else "Museo del Prado")
    by_title = {cl.commons_title(_wd_url(f"{cid}.jpg")): info for cid, info in files.items()}

    def lookup(titles):
        return {t: lp.commons_result(3000, 4000, "image/jpeg", by_title[t]) for t in titles}

    out = lp.promote(conn, phases=("wikidata",), limit=10, sleep=lambda s: None, commons_lookup=lookup)
    assert out["promoted"] == 1
    assert _row(conn, "wikidata_Q10") == ("publish_ready", "CC0-1.0", "verified_open_usable")
    assert _row(conn, "wikidata_Q11") == ("licence_excluded", "CC-BY-SA-4.0", "licence_not_open")
    assert _row(conn, "wikidata_Q12") == ("research_only", "CC-BY-4.0", "attribution_required")
    assert _row(conn, "wikidata_Q13")[0] == "licence_excluded"   # Mauritshuis: never-source
    reasons = json.loads(conn.execute("SELECT reasons_json FROM library_promotion_log "
                                      "WHERE canonical_id = 'wikidata_Q11'").fetchone()[0])
    assert reasons == ["commons_licence:CC-BY-SA-4.0"]
    assert out["stats"]["commons_licence:ok"] == 1 and out["stats"]["commons_licence:no"] == 2


def test_commons_sizes_request_carries_the_licence_fields():
    class Resp:
        status_code = 200
        def json(self):
            return {"query": {"pages": [{"title": "File:A.jpg", "imageinfo": [
                {"width": 3000, "height": 4000, "mime": "image/jpeg", **_info("cc0", "CC0", "True")}]}]}}

    class Session:
        params = None
        def get(self, url, params=None, headers=None, **k):
            Session.params, Session.headers = params, headers
            return Resp()

    res = lp.commons_image_sizes(["File:A.jpg"], session=Session(), sleep=lambda s: None)
    assert "extmetadata" in Session.params["iiprop"] and Session.headers["User-Agent"] == cl.USER_AGENT
    assert cl.file_licence(res["File:A.jpg"]["commons_info"]).licence == "CC0-1.0"


# ----------------------------------------------------------------------------- collector

def _binding(qid, img):
    def lit(v):
        return {"type": "literal", "value": v}
    return {"item": {"type": "uri", "value": f"http://www.wikidata.org/entity/{qid}"}, "itemLabel": lit(f"Work {qid}"),
            "creatorLabel": lit("Charles C. Ingham"),
            "img": {"type": "uri", "value": f"http://commons.wikimedia.org/wiki/Special:FilePath/{quote(img)}"}}


class _CommonsClient:
    def __init__(self, licences, error=None):
        self.licences, self.error, self.batches = licences, error, []

    def get_json(self, url, *, params=None, headers=None, timeout=45.0):
        assert url == cl.COMMONS_API and headers["User-Agent"] == cl.USER_AGENT
        titles = params["titles"].split("|")
        self.batches.append(len(titles))
        if self.error:
            return {"error": {"code": self.error}}
        return {"query": {"pages": [{"title": t, "imageinfo": [self.licences[t]]} if t in self.licences
                                    else {"title": t, "missing": True} for t in titles]}}


PRADO = MuseumChoice("Q160112", "Museo del Prado", "only")


def test_collector_gives_new_rows_their_file_licence():
    from src.library_collectors import apply_commons_licences, normalize_wikidata_painting

    cands = [normalize_wikidata_painting(_binding(f"Q{i}", f"P{i}.jpg"), PRADO, "1656") for i in range(120)]
    licences = {f"File:P{i}.jpg": _info() for i in range(120)}
    licences["File:P1.jpg"] = _info("cc0", "CC0", "True")
    licences["File:P2.jpg"] = _info("cc-by-sa-4.0", "CC BY-SA 4.0", "True")
    del licences["File:P3.jpg"]
    client = _CommonsClient(licences)
    apply_commons_licences(client, cands)
    assert client.batches == [50, 50, 20]
    assert [cands[i].row["image_license"] for i in range(4)] == ["PDM-1.0", "CC0-1.0", "CC-BY-SA-4.0", "unknown"]
    assert cands[2].raw["commons_licence"]["verdict"] == "no"
    decisions = [lc.classify_candidate(c).quality_class for c in cands[:4]]
    assert decisions[2] == decisions[3] == "rejected:rights_unverified"
    assert not decisions[0].startswith("rejected") and not decisions[1].startswith("rejected")


def test_collector_pauses_instead_of_assuming_a_licence():
    from src.library_collectors import SourceBlocked, apply_commons_licences, normalize_wikidata_painting

    cands = [normalize_wikidata_painting(_binding("Q1", "P1.jpg"), PRADO, "1656")]
    with pytest.raises(SourceBlocked):
        apply_commons_licences(_CommonsClient({}, error="maxlag"), cands)
    assert cands[0].row["rights_state"] == "unverified"


def test_legacy_builder_drops_rows_whose_file_was_not_read():
    from scripts.build_artwork_library import apply_commons_licences

    rows = [{"canonical_id": f"wikidata_Q{i}", "museum_name": "Museo del Prado", "image_url": _wd_url(f"F{i}.jpg"),
             "rights_state": "verified_open_usable", "image_license": "PDM-1.0"} for i in range(60)]

    class Resp:
        def __init__(self, status, payload): self.status_code, self._payload = status, payload
        def json(self): return self._payload

    class Session:
        calls = 0
        def get(self, url, params=None, **k):
            Session.calls += 1
            if Session.calls > 1:
                return Resp(429, {})
            titles = params["titles"].split("|")
            infos = [_info("cc-by-sa-3.0", "CC BY-SA 3.0", "True") if t == "File:F0.jpg" else _info() for t in titles]
            return Resp(200, {"query": {"pages": [{"title": t, "imageinfo": [i]} for t, i in zip(titles, infos)]}})

    out = apply_commons_licences(rows, session=Session(), sleep=lambda s: None)
    assert len(out) == 50   # the second batch got 429: those 10 rows are not written this run
    assert out[0]["image_license"] == "CC-BY-SA-3.0" and out[0]["rights_state"] == "licence_not_open"
    assert out[1]["rights_state"] == "verified_open_usable"


# ----------------------------------------------------------------------------- backfill script

def test_backfill_dry_run_then_apply(conn, tmp_path):
    from scripts import check_wikidata_licences as chk

    _add(conn, "wikidata_Q1")
    _add(conn, "wikidata_Q2", name="Shared.jpg")
    _add(conn, "wikidata_Q3", tier="research_only")
    rows = chk.select_rows(conn)
    infos = {"File:wikidata Q1.jpg": _info(), "File:Shared.jpg": _info("cc-by-sa-4.0", "CC BY-SA 4.0", "True")}
    results = chk.check(rows, infos)   # Q3 was not read (e.g. the run stopped at a 429): no result
    assert [(r["canonical_id"], r["new_tier"]) for r in results] == [
        ("wikidata_Q1", "publish_ready"), ("wikidata_Q2", "licence_excluded")]

    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps({"packages": [{"id": "pkg1", "state": "READY", "content": {"artworks": [
        {"id": "wikidata_Q2", "title": "Work", "museum": "Prado"}, {"id": "nga_1"}]}}]}))
    rep = chk.report(results, selected=3, stop_reason="http_429", hits=chk.queue_hits(queue, results))
    assert rep["rows_unread"] == 1 and rep["tier_changes"] == {"publish_ready->licence_excluded": 1}
    assert [h["package_id"] for h in rep["queue_packages_with_failing_works"]] == ["pkg1"]

    conn.execute("UPDATE normalized_artworks SET image_url = 'https://commons.wikimedia.org/wiki/Special:FilePath/New.jpg' "
                 "WHERE canonical_id = 'wikidata_Q1'")
    conn.commit()
    out = chk.apply(conn, results)
    assert out["skipped_changed_rows"] == 1 and out["tier_changes"] == {"publish_ready->licence_excluded": 1}
    assert _row(conn, "wikidata_Q2")[0] == "licence_excluded"
    again = chk.apply(conn, results)   # a later apply of a larger file keeps the first record
    assert again["written"] == 0 and again["skipped_already_checked"] == 1
    assert conn.execute("SELECT previous_archive_tier FROM commons_licence_check WHERE canonical_id = 'wikidata_Q2'"
                        ).fetchone()[0] == "publish_ready"
    assert [r["canonical_id"] for r in chk.select_rows(conn)] == ["wikidata_Q1", "wikidata_Q3"]


def test_backfill_fetch_waits_out_429_then_stops_and_keeps_what_it_read():
    from scripts import check_wikidata_licences as chk

    class Resp:
        def __init__(self, status, titles):
            self.status_code, self.titles = status, titles
        def json(self):
            return {"query": {"pages": [{"title": t, "imageinfo": [_info()]} for t in self.titles]}}

    calls = []

    def get(params):
        calls.append(params)
        return Resp(200 if len(calls) == 1 else 429, params["titles"].split("|"))

    slept = []
    infos, stop = chk.fetch_infos([f"File:{i}.jpg" for i in range(120)], get=get, sleep=slept.append)
    # The 429 is waited out (at least 60 s) RATE_LIMIT_RETRIES times, then the run stops with what it read.
    assert stop == "http_429" and len(infos) == 50 and len(calls) == 2 + chk.RATE_LIMIT_RETRIES
    assert slept == [chk.REQUEST_GAP_S] + [60.0] * chk.RATE_LIMIT_RETRIES


def test_backfill_waits_on_maxlag_then_continues():
    from scripts import check_wikidata_licences as chk

    answers = [{"error": {"code": "maxlag"}}, {"query": {"pages": [{"title": "File:A.jpg", "imageinfo": [_info()]}]}}]

    class Resp:
        status_code = 200
        def __init__(self, payload): self.payload = payload
        def json(self): return self.payload

    slept = []
    infos, stop = chk.fetch_infos(["File:A.jpg"], get=lambda p: Resp(answers.pop(0)), sleep=slept.append)
    assert stop is None and infos["File:A.jpg"] and slept == [10.0]


def test_backfill_retries_a_network_error_then_gives_up():
    import requests

    from scripts import check_wikidata_licences as chk

    def get(params):
        raise requests.ReadTimeout("slow")

    slept = []
    infos, stop = chk.fetch_infos(["File:A.jpg"], get=get, sleep=slept.append)
    assert stop == "network:ReadTimeout" and infos == {} and slept == [30.0] * chk.NETWORK_RETRIES


def test_backfill_saves_results_while_it_reads(tmp_path, monkeypatch):
    from scripts import check_wikidata_licences as chk

    monkeypatch.setattr(chk, "SAVE_EVERY", 2)
    rows = [{"canonical_id": f"wikidata_Q{i}", "image_url": _wd_url(f"F{i}.jpg"), "archive_tier": "publish_ready",
             "museum_name": "Museo del Prado"} for i in range(4)]
    path = tmp_path / "results.jsonl"
    path.write_text('{"canonical_id": "wikidata_Q99"}\n')

    class Resp:
        status_code = 200
        def __init__(self, titles): self.titles = titles
        def json(self):
            return {"query": {"pages": [{"title": t, "imageinfo": [_info()]} for t in self.titles]}}

    calls = []

    def get(params):
        calls.append(params)
        if len(calls) == 2:
            raise KeyboardInterrupt   # the process is stopped during the second part
        return Resp(params["titles"].split("|"))

    with pytest.raises(KeyboardInterrupt):
        chk.read_rows(rows, path, get=get, sleep=lambda s: None)
    saved = [json.loads(line)["canonical_id"] for line in path.read_text().splitlines()]
    assert saved == ["wikidata_Q99", "wikidata_Q0", "wikidata_Q1"]


def test_recheck_writes_a_changed_licence_and_keeps_the_first_previous_values(conn):
    from scripts import check_wikidata_licences as chk

    _add(conn, "wikidata_Q1")
    first = chk.check(chk.select_rows(conn), {"File:wikidata Q1.jpg": _info()})
    assert chk.apply(conn, first)["written"] == 1 and _row(conn, "wikidata_Q1")[0] == "publish_ready"
    before = conn.execute("SELECT previous_archive_tier, previous_image_license, previous_rights_state "
                          "FROM commons_licence_check").fetchone()
    changed = chk.check(chk.select_rows(conn, recheck=True),
                        {"File:wikidata Q1.jpg": _info("cc-by-sa-4.0", "CC BY-SA 4.0", "True")})
    out = chk.apply(conn, changed)
    assert out["tier_changes"] == {"publish_ready->licence_excluded": 1}
    assert _row(conn, "wikidata_Q1")[0] == "licence_excluded"
    assert conn.execute("SELECT previous_archive_tier, previous_image_license, previous_rights_state "
                        "FROM commons_licence_check").fetchone() == before
    assert chk.apply(conn, changed)["skipped_already_checked"] == 1
