"""Code floor and brief helpers of the Claude spec writer (src/spec_writer.py)."""
from src.autonomous_gate import GateContext
from src.spec_writer import FACTS_PER_FIELD, check_spec, compact_facts

TOPIC = {"topic_id": "artist_focus_test", "title_en": "Test Painter Light", "verification_status": "verified_ready",
         "library_coverage": 8, "library_coverage_total": 8, "selection_criteria": {"artist": "Ada Painter"}}


def _record(i):
    return {"canonical_id": f"nga_{i}", "id": f"nga_{i}", "title": f"Study {i}", "artist": "Ada Painter",
            "date": f"16{i}0", "medium": "oil on canvas", "museum": "National Gallery of Art",
            "rights_state": "verified_open_usable", "is_public_domain": True, "license": "CC0-1.0"}


RECORDS = {f"nga_{i}": _record(i) for i in range(1, 8)}


def _spec(**copy):
    credits = "\n".join(f"Ada Painter, Study {i}, 16{i}0. National Gallery of Art" for i in range(1, 7))
    base = {"headline": "Painter and the window", "cover_kicker": "Where the light starts",
            "caption": f"Ada Painter keeps the window on the left.\n\n{credits}\n\nImages: public domain.\n\n#arthistory"}
    return {"key": "painter-01", "topic_id": "artist_focus_test", "pinned_ids": [f"nga_{i}" for i in range(1, 7)],
            "verified": "2026-12-14: records", "copy": {**base, **copy}, "copy_record": {"origin": "claude_spec_writer"}}


def _check(spec, **kwargs):
    return check_spec(spec, records=RECORDS, pool_by_id={"artist_focus_test": TOPIC},
                      ctx=kwargs.pop("ctx", GateContext()), **kwargs)


def test_clean_spec_passes():
    assert _check(_spec()) == []


def test_em_dash_and_missing_cover_term_fail():
    failures = _check(_spec(headline="Light — and shade", cover_kicker="Window"))
    assert "em_dash:headline" in failures and "topic_term_not_on_cover" in failures


def test_unknown_work_and_used_topic_fail():
    spec = _spec()
    spec["pinned_ids"] = [*spec["pinned_ids"][:5], "met_999"]
    assert _check(spec) == ["pinned_not_publish_ready:met_999"]
    assert _check(_spec(), taken_topics={"artist_focus_test"}) == ["topic_already_used"]


def test_queued_work_fails_repetition():
    failures = _check(_spec(), ctx=GateContext(queued_ids=frozenset({"nga_3"})))
    assert failures == ["already_in_queue:nga_3"]


def test_compact_facts_keeps_chosen_fields_and_caps_them():
    rows = [{"field": "keyword", "value": "x"}] + [{"field": "depicts", "value": "v" * 900, "source": "s"}] * 6
    facts = compact_facts(rows)
    assert len(facts) == FACTS_PER_FIELD and all(len(f["value"]) == 600 for f in facts)


def test_sources_must_have_claim_and_http_url():
    spec = _spec()
    spec["sources"] = [{"claim": "Born in Mora", "url": "https://www.wikidata.org/wiki/Q312616"},
                       {"claim": "x", "url": ""}, {"claim": "", "url": "ftp://a"}]
    assert _check(spec) == ["sources_malformed:1", "sources_malformed:2"]


def test_spec_without_sources_still_passes():
    assert _check(_spec()) == []
