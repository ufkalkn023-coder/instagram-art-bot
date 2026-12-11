"""Japan Search: promotion only with a licence stated in the item record (owner decision 2026-12-11)."""
from __future__ import annotations

import pytest
import requests

from src import jpsearch_licence as jl
from src import library_collection as lc
from src import library_promotion as lp
from tests.test_library_promotion import _add, _ok, _tier


@pytest.fixture()
def conn(tmp_path):
    c = lc.open_library(tmp_path / "lib.sqlite3")
    lp.ensure_promotion_schema(c)
    yield c
    c.close()


def _jp(conn, cid, url="https://museumcollection.tokyo/thumb/1-S.jpg", tier="research_only"):
    _add(conn, f"jpsearch_{cid}", museum="jpsearch", url=url, tier=tier, artist="Katsushika Hokusai",
         licence="PDM-1.0", title=f"Wave {cid}")
    conn.execute("UPDATE normalized_artworks SET source_object_id=? WHERE canonical_id=?", (cid, f"jpsearch_{cid}"))
    conn.commit()


def _record(rights, url="https://museumcollection.tokyo/full/1-L.jpg"):
    return {"common": {"contentsRightsType": rights, "contentsUrl": [url] if url else []}}


@pytest.mark.parametrize("rights,verdict", [("pdm", "open"), ("PDM", "open"), ("cc0", "open"),
                                            ("publicdomain", "open"), ("ccby", "not_open"),
                                            ("ccbysa", "not_open"), ("inc", "not_open"), ("", "not_open")])
def test_only_stated_public_domain_or_cc0_is_open(rights, verdict):
    assert jl.rights_verdict(_record(rights))[0] == verdict


def test_reverify_records_verdicts_and_keeps_previous_values(conn):
    for cid in ("a", "b", "c", "d"):
        _jp(conn, cid)
    responses = {"a": (200, _record("cc0")), "b": (200, _record("ccby")), "c": (404, None)}

    def fetch(sid):
        if sid == "d":
            raise requests.ConnectionError("offline")
        return responses[sid]

    out = jl.reverify(conn, fetch=fetch, sleep=lambda s: None)
    assert out["open"] == 1 and out["not_open"] == 1 and out["missing"] == 1 and out["transient"] == 1
    assert out["remaining"] == 1  # the offline row is retried later
    licence, url, w, rights = conn.execute("SELECT image_license, image_url, image_width, rights_state "
                                           "FROM normalized_artworks WHERE canonical_id='jpsearch_a'").fetchone()
    assert (licence, url, w, rights) == ("CC0-1.0", "https://museumcollection.tokyo/full/1-L.jpg", None,
                                         "verified_open_usable")
    for cid in ("b", "c"):
        assert conn.execute("SELECT rights_state, archive_tier FROM normalized_artworks WHERE canonical_id=?",
                            (f"jpsearch_{cid}",)).fetchone() == ("licence_unconfirmed", "research_only")
    prev = conn.execute("SELECT previous_image_url, previous_image_license, previous_rights_state "
                        "FROM jpsearch_licence_check WHERE canonical_id='jpsearch_b'").fetchone()
    assert prev == ("https://museumcollection.tokyo/thumb/1-S.jpg", "PDM-1.0", "verified_open_usable")


def test_rate_limit_stops_the_pass(conn):
    _jp(conn, "a")
    _jp(conn, "b")
    out = jl.reverify(conn, fetch=lambda sid: (429, None), sleep=lambda s: None)
    assert out["http_429"] == 1 and out["remaining"] == 2


def test_unchecked_and_not_open_jpsearch_rows_are_never_promoted(conn, monkeypatch):
    monkeypatch.setattr(lp, "JPSEARCH_IMAGE_HOSTS", ("museumcollection.tokyo",))
    _jp(conn, "open")
    _jp(conn, "closed")
    _jp(conn, "unchecked")
    jl.reverify(conn, limit=2, fetch=lambda sid: (200, _record("pdm" if sid == "open" else "ccby")),
                sleep=lambda s: None)
    out = lp.promote(conn, phases=("weak_topics", "museums"), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 1
    assert _tier(conn, "jpsearch_open") == "publish_ready"
    assert _tier(conn, "jpsearch_closed") == "research_only"
    assert _tier(conn, "jpsearch_unchecked") == "research_only"


def test_jpsearch_hosts_serve_only_jpsearch_rows(conn, monkeypatch):
    monkeypatch.setattr(lp, "JPSEARCH_IMAGE_HOSTS", ("museumcollection.tokyo",))
    assert "museumcollection.tokyo" in lp.allowed_hosts("museums", "jpsearch")
    assert "museumcollection.tokyo" not in lp.allowed_hosts("museums", "nga")
    _add(conn, "nga_1", url="https://museumcollection.tokyo/x.jpg")
    out = lp.promote(conn, phases=("museums",), limit=10, probe=_ok(), sleep=lambda s: None)
    assert out["promoted"] == 0 and out["stats"]["skipped_host_not_allowlisted"] == 1


def test_real_jpsearch_allowlist_is_explicit_hosts_only():
    assert lp.JPSEARCH_IMAGE_HOSTS, "the allowlist names the provider image servers"
    assert all("." in h and "*" not in h and h == h.lower() for h in lp.JPSEARCH_IMAGE_HOSTS)
    assert not set(lp.JPSEARCH_IMAGE_HOSTS) & set(lc.IMAGE_HOST_ALLOWLIST)
