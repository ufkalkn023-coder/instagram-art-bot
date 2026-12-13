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


# ----------------------------------------------------------------------------- NDL full-size images
NDL = "https://www.dl.ndl.go.jp/api/iiif/971864/R0000001/full/256,/0/default.jpg"


def test_ndl_full_url_only_rewrites_the_thumbnail_pattern():
    assert jl.ndl_full_url(NDL) == "https://www.dl.ndl.go.jp/api/iiif/971864/R0000001/full/full/0/default.jpg"
    assert jl.ndl_full_url("https://www.dl.ndl.go.jp/api/iiif/971864/R0000001/full/full/0/default.jpg") is None
    assert jl.ndl_full_url("https://evil.example/api/iiif/1/R1/full/256,/0/default.jpg") is None


@pytest.mark.parametrize("result,verdict,reason", [
    ({"ok": True, "status": 200, "width": 2400, "height": 1600}, "upgraded", "ok"),
    ({"ok": True, "status": 206, "width": 2400, "height": 1600}, "kept", "http_206"),
    ({"ok": True, "status": 200, "width": 2400, "height": 1000}, "kept", "below_1080px"),
    ({"ok": True, "status": 200, "width": None, "height": None}, "kept", "size_unknown"),
    ({"ok": False, "status": 404, "reason": "http_404"}, "kept", "http_404"),
])
def test_only_a_200_with_short_edge_1080_upgrades(result, verdict, reason):
    assert jl.upgrade_verdict(result) == (verdict, reason)


def _ndl(conn, cid, rights="pdm"):
    _jp(conn, cid, url=NDL.replace("971864", cid))
    jl.reverify(conn, fetch=lambda sid: (200, _record(rights, url=None)), sleep=lambda s: None)


def test_upgrade_keeps_the_old_address_and_changes_only_passing_rows(conn):
    _ndl(conn, "big")
    _ndl(conn, "small")
    sizes = {"big": (3000, 2000), "small": (900, 700)}

    def probe(url):
        w, h = sizes[url.split("/iiif/")[1].split("/")[0]]
        return {"ok": True, "status": 200, "width": w, "height": h}

    out = jl.upgrade_ndl_images(conn, probe=probe, sleep=lambda s: None)
    assert out["upgraded"] == 1 and out["kept"] == 1 and out["pending"] == 0
    url, w, h, aspect = conn.execute("SELECT image_url, image_width, image_height, aspect_ratio FROM "
                                     "normalized_artworks WHERE canonical_id='jpsearch_big'").fetchone()
    assert url.endswith("/big/R0000001/full/full/0/default.jpg") and (w, h, aspect) == (3000, 2000, 1.5)
    assert conn.execute("SELECT image_url FROM normalized_artworks WHERE canonical_id='jpsearch_small'"
                        ).fetchone()[0] == NDL.replace("971864", "small")
    old = dict(conn.execute("SELECT canonical_id, old_image_url FROM image_url_upgrades"))
    assert old == {"jpsearch_big": NDL.replace("971864", "big"), "jpsearch_small": NDL.replace("971864", "small")}
    assert jl.upgrade_ndl_images(conn, probe=probe, sleep=lambda s: None)["checked"] == 0  # never re-checked


def test_upgrade_skips_not_open_rows_and_retries_transient_failures(conn):
    _ndl(conn, "closed", rights="ccby")
    _ndl(conn, "flaky")
    calls = []
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None, probe=lambda u: calls.append(u) or
                                {"ok": False, "reason": "net_Timeout", "transient": True})
    assert len(calls) == 1 and "flaky" in calls[0]
    assert out["transient"] == 1 and out["pending"] == 2  # nothing recorded: retried next time


def test_sample_limit_checks_only_that_many(conn):
    for i in range(5):
        _ndl(conn, f"s{i}")
    out = jl.upgrade_ndl_images(conn, limit=2, sleep=lambda s: None,
                                probe=lambda u: {"ok": True, "status": 200, "width": 2000, "height": 2000})
    assert out["checked"] == 2 and out["upgraded"] == 2 and out["pending"] == 3


def test_unranged_probe_sends_no_range_header_and_reports_status(monkeypatch):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1200, 1100)).save(buf, "JPEG")
    seen = {}

    class Resp:
        status_code = 200
        headers = {"content-type": "image/jpeg"}

        def iter_content(self, n):
            yield buf.getvalue()

        def close(self):
            pass

    class Session:
        def get(self, url, headers, **kw):
            seen.update(headers)
            return Resp()

    monkeypatch.setattr(lc, "_host_allowed", lambda host, resolve=None: True)
    out = lc.probe_image("https://www.dl.ndl.go.jp/x.jpg", session=Session(), ranged=False)
    assert "Range" not in seen and out["status"] == 200 and (out["width"], out["height"]) == (1200, 1100)
    lc.probe_image("https://www.dl.ndl.go.jp/x.jpg", session=Session())
    assert "Range" in seen


def test_ndl_rate_limit_stops_the_pass_and_waits_between_requests(conn):
    for i in range(3):
        _ndl(conn, f"r{i}")
    sleeps = []
    answers = iter([{"ok": True, "status": 200, "width": 2000, "height": 2000},
                    {"ok": False, "status": 429, "reason": "http_429", "transient": True}])
    out = jl.upgrade_ndl_images(conn, sleep=sleeps.append, probe=lambda u: next(answers))
    assert out["upgraded"] == 1 and out["rate_limited"] == 1 and out["pending"] == 2
    assert sleeps == [jl.NDL_REQUEST_INTERVAL_S]


def _rate_limited(retry_after=None):
    return {"ok": False, "status": 429, "reason": "http_429", "transient": True, "retry_after": retry_after}


def test_ndl_429_pauses_with_retry_after_through_pause_for(conn):
    from datetime import datetime, timedelta, timezone

    for i in range(3):
        _ndl(conn, f"p{i}")
    t0 = datetime(2026, 12, 12, 1, 30, tzinfo=timezone.utc)
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None, probe=lambda u: _rate_limited(7200), now=lambda: t0)
    assert out["paused_until"] == "2026-12-12T03:30:00Z"  # lc.pause_for: Retry-After seconds
    status, until, detail = conn.execute("SELECT status, paused_until, status_detail FROM collection_source_state "
                                         "WHERE stream='jpsearch:ndl_full_size'").fetchone()
    assert (status, until) == ("paused", "2026-12-12T03:30:00Z") and "429" in detail

    calls = []
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None, now=lambda: t0 + timedelta(hours=1),
                                probe=lambda u: calls.append(u) or {"ok": True, "status": 200, "width": 2000,
                                                                     "height": 2000})
    assert calls == [] and out["checked"] == 0  # still paused: no request at all
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None, now=lambda: t0 + timedelta(hours=3),
                                probe=lambda u: {"ok": True, "status": 200, "width": 2000, "height": 2000})
    assert out["upgraded"] == 3
    assert conn.execute("SELECT status, paused_until FROM collection_source_state "
                        "WHERE stream='jpsearch:ndl_full_size'").fetchone() == ("active", None)


def test_ndl_without_retry_after_rests_an_hour():
    from src import library_collection as lc_

    assert lc_.pause_for("RATE_LIMITED", None).total_seconds() == 3600


def test_two_nights_in_a_row_with_429_halve_the_quota_and_a_clean_night_resets_the_streak(conn):
    from datetime import datetime, timedelta, timezone

    for i in range(300):
        _ndl(conn, f"q{i:03d}")
    night = datetime(2026, 12, 12, 1, 30, tzinfo=timezone.utc)
    ok = {"ok": True, "status": 200, "width": 2000, "height": 2000}

    def run(day, answers):
        it = iter(answers)
        return jl.upgrade_ndl_images(conn, limit=200, sleep=lambda s: None, now=lambda: night + timedelta(days=day),
                                     probe=lambda u: next(it, ok))

    assert run(0, [ok, _rate_limited()])["quota"] == 200        # night 1: 429 (streak 1)
    assert run(1, [_rate_limited()])["quota"] == 200            # night 2: 429 again -> halved
    assert run(2, [])["quota"] == 100                           # night 3 runs at half and is clean
    assert run(3, [_rate_limited()])["quota"] == 100            # one 429 after a clean night: no halving
    out = run(4, [])
    assert out["quota"] == 100 and out["checked"] <= 100
    assert jl.ndl_quota({"halvings": 10}, 200) == jl.NDL_MIN_LIMIT


def test_probe_reports_retry_after_on_429(monkeypatch):
    class Resp:
        status_code = 429
        headers = {"Retry-After": "120"}

        def close(self):
            pass

    class Session:
        def get(self, url, headers, **kw):
            return Resp()

    monkeypatch.setattr(lc, "_host_allowed", lambda host, resolve=None: True)
    out = lc.probe_image("https://www.dl.ndl.go.jp/x.jpg", session=Session(), ranged=False)
    assert out["status"] == 429 and out["retry_after"] == 120.0 and out["transient"] is True


def test_ndl_host_check_failure_is_retried_not_recorded(conn):
    _ndl(conn, "h0")
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None,
                                probe=lambda u: {"ok": False, "reason": "url_not_allowed", "transient": False,
                                                 "bytes": 0, "status": None})
    assert out["host_check_failed"] == 1 and out["pending"] == 1
    assert conn.execute("SELECT COUNT(*) FROM image_url_upgrades").fetchone()[0] == 0
    out = jl.upgrade_ndl_images(conn, sleep=lambda s: None,
                                probe=lambda u: {"ok": True, "status": 200, "width": 2000, "height": 1500})
    assert out["upgraded"] == 1 and out["pending"] == 0
