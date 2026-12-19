"""Code floor and brief helpers of the Claude spec writer (src/spec_writer.py)."""
import json as _json
from pathlib import Path

from src.autonomous_gate import GateContext
from src.spec_writer import (
    topics_to_skip,
    FACTS_PER_FIELD,
    build_brief,
    check_spec,
    classify_claude_run,
    compact_facts,
    pending_spec_count,
    promote_reviewed,
    record_run,
    topics_needed,
)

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
    assert "em_dash:headline" in failures  # owner rule: hard
    assert "topic_term_not_on_cover" not in failures  # style: the review's call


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


# ------------------------------------------------------------------ nightly run helpers


def test_topics_needed_covers_missing_packages_at_the_approval_rate():
    assert topics_needed(10, 0, posts_per_day=4) == 0  # at target
    assert topics_needed(9, 4, posts_per_day=4) == 0  # pending specs fill the gap
    assert topics_needed(9, 1, posts_per_day=4) == 6  # 3 missing / 0.5
    assert topics_needed(2, 0, posts_per_day=4) == 8  # capped per night


def test_pending_specs_skip_done_keys_and_topics():
    specs = [{"key": "a-01", "topic_id": "t1"}, {"key": "b-01", "topic_id": "t2"}, {"key": "c-01", "topic_id": "t3"}]
    assert pending_spec_count(specs, {"done": {"a-01": "p", "t2": "p"}}) == 1


def test_classify_claude_run():
    ok = {"is_error": False, "result": "done"}
    assert classify_claude_run(0, ok, "") == "ok"
    assert classify_claude_run(None, None, "", timed_out=True) == "timeout"
    assert classify_claude_run(1, None, "Not logged in. Please run /login") == "not_logged_in"
    assert classify_claude_run(0, {"is_error": True, "result": "Claude usage limit reached"}, "") == "usage_limit"
    assert classify_claude_run(2, None, "boom") == "claude_error"
    for message in ("5-hour limit reached ∙ resets 9pm", "You've hit your 5-hour limit · resets 9:30pm",
                    "You've hit your weekly limit, resets Dec 19 at 5am", "You've reached your Opus limit"):
        assert classify_claude_run(1, {"is_error": True, "result": message}, "") == "usage_limit", message
    for message in ("The caption is over the 2200 character limit", "The caption exceeded the 2200 character limit",
                    "file exceeds the size limit", "Reached the turn limit"):
        assert classify_claude_run(1, {"is_error": True, "result": message}, "") == "claude_error", message


def test_only_topics_the_run_decided_against_wait_thirty_days():
    drafts = {"ok-01": "approved", "bad-01": "refused", "open-01": "unjudged", "half-01": "floor"}
    topics = ["approved", "refused", "unjudged", "floor", "gave_up", "never_reached"]
    skip = topics_to_skip(topics, finished={"approved", "refused", "unjudged", "gave_up"}, drafts=drafts,
                          promoted=["ok-01"], undecided=["open-01"])
    assert skip == ["refused", "floor", "gave_up"]
    # 2026-12-18: the limit came before any verdict, and every topic was skipped anyway.
    assert topics_to_skip(["a", "b"], finished=set(), drafts={"a-01": "a"}, promoted=[], undecided=["a-01"]) == []


def test_promote_reviewed_moves_only_promoted(tmp_path):
    passed, verdicts, auto = tmp_path / "passed", tmp_path / "verdicts", tmp_path / "auto"
    passed.mkdir()
    verdicts.mkdir()
    for key in ("good-01", "bad-01", "lost-01"):
        (passed / f"{key}.json").write_text(_json.dumps({"key": key}))
    (verdicts / "good-01.json").write_text(_json.dumps({"verdict": "promote"}))
    (verdicts / "bad-01.json").write_text(_json.dumps({"verdict": "reject", "reasons": ["wrong date"]}))
    out = promote_reviewed(passed, verdicts, auto)
    assert out == {"promoted": ["good-01"], "rejected": [{"key": "bad-01", "reasons": ["wrong date"]}],
                   "no_verdict": ["lost-01"]}
    assert [p.name for p in auto.iterdir()] == ["good-01.json"]


def test_record_run_keeps_the_last_thirty():
    doc = None
    for i in range(35):
        doc = record_run(doc, {"started_at": f"t{i}", "state": "ok"})
    assert len(doc["runs"]) == 30 and doc["runs"][-1]["started_at"] == "t34" and doc["last_run_at"] == "t34"


def test_launchd_template_runs_nightly_with_the_claude_path():
    import plistlib
    from pathlib import Path

    plist = plistlib.loads(Path("ops/launchd/com.artfolio.spec-writer.plist").read_bytes())
    assert plist["ProgramArguments"][1:] == ["__REPO__/scripts/spec_writer.py", "run", "--apply"]
    assert plist["StartCalendarInterval"] == {"Hour": 4, "Minute": 10}
    assert plist["EnvironmentVariables"]["PATH"].startswith("__HOME__/.local/bin")
    assert "ANTHROPIC_API_KEY" not in plist["EnvironmentVariables"]


def test_promote_refuses_to_overwrite_and_mismatched_names(tmp_path):
    passed, verdicts, auto = tmp_path / "passed", tmp_path / "verdicts", tmp_path / "auto"
    passed.mkdir()
    verdicts.mkdir()
    auto.mkdir()
    (passed / "dup-01.json").write_text(_json.dumps({"key": "dup-01"}))
    (auto / "dup-01.json").write_text("{}")
    (passed / "odd-01.json").write_text(_json.dumps({"key": "other-01"}))
    for key in ("dup-01", "odd-01"):
        (verdicts / f"{key}.json").write_text(_json.dumps({"verdict": "promote"}))
    out = promote_reviewed(passed, verdicts, auto)
    assert out["promoted"] == []
    assert {r["key"] for r in out["rejected"]} == {"dup-01", "odd-01"}
    assert (auto / "dup-01.json").read_text() == "{}"


def test_web_allowlist_names_only_source_hosts():
    from src.spec_writer import web_allowlist

    rules = web_allowlist(["https://www.nga.gov/collection/x", "https://clevelandart.org/art/1", "bad"])
    assert "WebFetch(domain:www.nga.gov)" in rules and "WebFetch(domain:clevelandart.org)" in rules
    assert "WebFetch(domain:en.wikipedia.org)" in rules and "WebSearch" in rules
    assert "WebFetch" not in rules  # never the bare, any-host rule


def test_pick_topics_artist_only_and_skips():
    from datetime import datetime, timezone

    from src.spec_writer import pick_topics, skip_list_update, skipped_topics

    def topic(tid, artist=None):
        return {"topic_id": tid, "title_en": tid, "verification_status": "verified_ready", "library_coverage": 9,
                "library_coverage_total": 9, "selection_criteria": {"artist": artist} if artist else {}}

    pool = [topic("series_renk_05"), topic("library_artist_a", "Ada A"), topic("library_artist_b", "Bo B")]
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    picked = pick_topics({}, pool, count=5, curated=(), rotation=(), lane_topics=None, now=now, artist_only=True)
    assert {t["topic_id"] for t in picked} == {"library_artist_a", "library_artist_b"}
    skips = skip_list_update({}, ["library_artist_a"], now)
    assert skipped_topics(skips, now) == {"library_artist_a"}
    later = datetime(2027, 1, 20, tzinfo=timezone.utc)
    assert skipped_topics(skips, later) == set()


def test_successful_run_mentioning_a_rate_limit_is_ok():
    # The review quoted a museum site's "rate limit" (HTTP 429) in its summary; the run itself succeeded.
    result = {"is_error": False, "result": "The Met page returned a rate limit, so I used the brief."}
    assert classify_claude_run(0, result, "") == "ok"


def test_work_range_matches_the_studio():
    from src.spec_writer import MAX_WORKS, MIN_WORKS
    from src.studio.service import PINNED_MAX, PINNED_MIN

    assert PINNED_MIN <= MIN_WORKS <= MAX_WORKS == PINNED_MAX
    spec = _spec()
    spec["pinned_ids"] = [f"nga_{i}" for i in range(1, 8)] + ["x1", "x2", "x3", "x4"]
    assert "work_count:11" in _check(spec)


def test_gate_drafts_keeps_only_specs_the_full_gate_passes(tmp_path):
    from src.spec_writer import gate_drafts

    drafts, passed = tmp_path / "floor", tmp_path / "passed"
    drafts.mkdir()
    for key in ("good-01", "fact-01", "boom-01"):
        (drafts / f"{key}.json").write_text(_json.dumps({"key": key}))

    def build(spec):
        if spec["key"] == "boom-01":
            raise RuntimeError("pinned_ids must name 4 to 10 works.")
        return ["caption_fact_errors:date_mismatch"] if spec["key"] == "fact-01" else []

    results = {r["file"]: r["failures"] for r in gate_drafts(drafts, passed, build)}
    assert results["good-01.json"] == [] and results["fact-01.json"] == ["caption_fact_errors:date_mismatch"]
    assert results["boom-01.json"][0].startswith("build_error:RuntimeError")
    assert [p.name for p in passed.iterdir()] == ["good-01.json"]


def test_caption_over_instagram_limit_fails_the_floor():
    long = _spec(caption="Ada Painter keeps the window on the left. " + "More light. " * 200 + "\n\n" +
                 "\n".join(f"Ada Painter, Study {i}, 16{i}0. National Gallery of Art" for i in range(1, 7)) +
                 "\n\n#arthistory")
    assert any(f.startswith("caption_too_long:") for f in _check(long))


def test_cover_headline_needs_four_to_eight_words():
    assert "headline_words:1" in _check(_spec(headline="Dogs"))
    assert not any(f.startswith("headline_words") for f in _check(_spec(headline="Painter dogs")))


def test_all_curated_counts_auto_specs_once(tmp_path):
    from scripts.spec_writer import _all_curated

    (tmp_path / "auto").mkdir()
    (tmp_path / "a-01.json").write_text('{"key": "a-01", "topic_id": "t1"}')
    (tmp_path / "auto" / "b-01.json").write_text('{"key": "b-01", "topic_id": "t2"}')
    assert [s["key"] for s in _all_curated(tmp_path)] == ["a-01", "b-01"]


def test_promote_records_the_review_on_the_copy_record(tmp_path):
    passed, verdicts, auto = tmp_path / "passed", tmp_path / "verdicts", tmp_path / "auto"
    passed.mkdir()
    verdicts.mkdir()
    (passed / "a-01.json").write_text(_json.dumps({"key": "a-01", "copy_record": {"origin": "claude_spec_writer"}}))
    (verdicts / "a-01.json").write_text(_json.dumps({"verdict": "promote", "checked": "all claims"}))
    promote_reviewed(passed, verdicts, auto)
    record = _json.loads((auto / "a-01.json").read_text())["copy_record"]
    assert record["review"]["verdict"] == "promote" and record["origin"] == "claude_spec_writer"


# A work may sit in one pending spec only: the second one would fail at packaging, because the
# first package's works are queued by then (repetition), and count toward the brake.
def test_pending_pinned_ids_skips_done_specs():
    from src.spec_writer import pending_pinned_ids

    specs = [{"key": "a-01", "topic_id": "t1", "pinned_ids": ["nga_1", "nga_2"]},
             {"key": "b-01", "topic_id": "t2", "pinned_ids": ["nga_3"]},
             {"key": "c-01", "topic_id": "t3", "pinned_ids": ["nga_4"]}]
    owners = pending_pinned_ids(specs, {"done": {"b-01": "pkg-1", "t3": "pkg-2"}})
    assert owners == {"nga_1": "a-01", "nga_2": "a-01"}


def test_work_pinned_in_another_pending_spec_fails():
    failures = check_spec(_spec(), records=RECORDS, pool_by_id={"artist_focus_test": TOPIC}, ctx=GateContext(),
                          pending_owners={"nga_2": "other-01", "nga_7": "other-01"})
    assert failures == ["pinned_in_pending_spec:nga_2:other-01"]


def test_own_pending_spec_is_not_a_conflict():
    failures = check_spec(_spec(), records=RECORDS, pool_by_id={"artist_focus_test": TOPIC}, ctx=GateContext(),
                          pending_owners={"nga_2": "painter-01"})
    assert failures == []


def test_check_drafts_rejects_a_second_draft_reusing_a_work(tmp_path, monkeypatch):
    import scripts.spec_writer as cli

    topic_b = {**TOPIC, "topic_id": "artist_focus_other"}
    monkeypatch.setattr(cli, "_pool", lambda overlay, pool: [TOPIC, topic_b])
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    curated = tmp_path / "curated"
    (curated / "auto").mkdir(parents=True)
    paths = {"overlay": tmp_path / "o.json", "pool": tmp_path / "p.json", "db": tmp_path / "db",
             "curated": curated, "state": tmp_path / "state.json", "briefs_root": tmp_path / "briefs"}
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    first = _spec()
    second = {**_spec(), "key": "painter-02", "topic_id": "artist_focus_other"}
    (drafts / "painter-01.json").write_text(_json.dumps(first))
    (drafts / "painter-02.json").write_text(_json.dumps(second))
    results, _ = cli.check_drafts(paths, drafts, None, offline=True)
    by_file = {r["file"]: r["failures"] for r in results}
    assert by_file["painter-01.json"] == []
    assert "pinned_in_pending_spec:nga_1:painter-01" in by_file["painter-02.json"]


def _studio_package(studio, package_id, status, cover, works):
    folder = studio / "packages" / package_id
    folder.mkdir(parents=True)
    manifest = {"id": package_id, "status": status, "cover_artwork": {"id": cover, "canonical_id": cover},
                "artworks": [{"id": w, "canonical_id": w} for w in works]}
    (folder / "manifest.json").write_text(_json.dumps(manifest))


def test_used_artwork_ids_counts_covers_of_drafts_and_approved_packages_only(tmp_path):
    from src.studio.service import manifest_artwork_ids

    _studio_package(tmp_path, "pkg-a", "approved", "nga_1", ["nga_2"])
    _studio_package(tmp_path, "pkg-b", "draft", "nga_3", ["nga_4"])
    _studio_package(tmp_path, "pkg-c", "rejected", "nga_5", ["nga_6"])
    assert manifest_artwork_ids(tmp_path) == {"nga_1", "nga_2", "nga_3", "nga_4"}


def test_check_drafts_rejects_a_work_that_is_the_cover_of_a_studio_package(tmp_path, monkeypatch):
    """2026-12-18: cassatt-02 pinned the cover of a queued package; Studio refused it with 422
    pinned_selection_failed, which stopped the autopilot run."""
    import scripts.spec_writer as cli

    monkeypatch.setattr(cli, "_pool", lambda overlay, pool: [TOPIC])
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    curated = tmp_path / "curated"
    (curated / "auto").mkdir(parents=True)
    studio = tmp_path / "studio"
    _studio_package(studio, "pkg-old", "draft", "nga_3", ["nga_7"])
    paths = {"overlay": tmp_path / "o.json", "pool": tmp_path / "p.json", "db": tmp_path / "db",
             "curated": curated, "state": tmp_path / "state.json", "briefs_root": tmp_path / "briefs",
             "studio": studio}
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    (drafts / "painter-01.json").write_text(_json.dumps(_spec()))
    results, _ = cli.check_drafts(paths, drafts, None, offline=True)
    assert results[0]["failures"], "a work already used by a Studio package must fail the code floor"
    assert any("nga_3" in f for f in results[0]["failures"])


# Backlog #298: in an artist topic every pinned work must be by the topic's artist.
def _with_artists(*artists):
    records = dict(RECORDS)
    for i, artist in enumerate(artists, start=1):
        records[f"nga_{i}"] = {**records[f"nga_{i}"], "artist": artist}
    return records


def _check_artists(*artists):
    return check_spec(_spec(), records=_with_artists(*artists), pool_by_id={"artist_focus_test": TOPIC},
                      ctx=GateContext())


def test_artist_topic_rejects_other_artist():
    failures = _check_artists("Bea Engraver")
    assert failures == ["topic_artist_mismatch:nga_1"]


def test_artist_topic_rejects_workshop_follower_and_copies():
    for name in ("Workshop of Ada Painter", "Circle of Ada Painter", "Follower of Ada Painter",
                 "After Ada Painter", "Copy after Ada Painter", "Style of Ada Painter", "School of Ada Painter"):
        assert _check_artists(name) == ["topic_artist_mismatch:nga_1"], name


def test_artist_topic_accepts_museum_attributions_by_the_artist():
    for name in ("Ada Painter (Dutch, 1600-1660)", "Attributed to Ada Painter", "Ada Painter and Workshop",
                 "Ada Painter and assistants", "Ada Painter after Bea Engraver", "ADA PAINTER", "Adá Painter"):
        assert _check_artists(name) == [], name


def test_thematic_topic_has_no_artist_rule():
    topic = {**TOPIC, "selection_criteria": {}}
    failures = check_spec(_spec(), records=_with_artists("Bea Engraver"), pool_by_id={"artist_focus_test": topic},
                          ctx=GateContext())
    assert failures == []


def test_artist_topic_accepts_name_variants():
    topic = {**TOPIC, "selection_criteria": {"artist": "Rembrandt"}}
    for name in ("Rembrandt van Rijn", "Rembrandt (Rembrandt van Rijn)"):
        failures = check_spec(_spec(), records=_with_artists(name, *[name] * 5), pool_by_id={"artist_focus_test": topic},
                              ctx=GateContext())
        assert not [f for f in failures if f.startswith("topic_artist")], (name, failures)
    topic = {**TOPIC, "selection_criteria": {"artist": "Rembrandt van Rijn"}}
    failures = check_spec(_spec(), records=_with_artists(*["Rembrandt (Rembrandt van Rijn)"] * 6),
                          pool_by_id={"artist_focus_test": topic}, ctx=GateContext())
    assert not [f for f in failures if f.startswith("topic_artist")]


def _artist_ok(topic_artist, work_artist):
    from src.spec_writer import same_artist, work_maker
    return same_artist(work_maker(work_artist), topic_artist)


def test_same_surname_different_artist_is_rejected():
    assert not _artist_ok("Jacques-Louis David", "Gerard David")
    assert not _artist_ok("John Singer Sargent", "Emily Sargent")
    assert not _artist_ok("Théodore Rousseau", "Henri Rousseau")
    assert not _artist_ok("Filippino Lippi", "Filippo Lippi")
    assert not _artist_ok("Adriaen van de Velde", "Willem van de Velde the Younger")


def test_given_name_spelling_variants_are_the_same_artist():
    assert _artist_ok("Hendrik Goltzius", "Hendrick Goltzius")
    assert _artist_ok("Henry Raeburn", "Sir Henry Raeburn")
    assert _artist_ok("Honore Daumier", "Honoré Daumier (French, 1808-1879)")
    assert _artist_ok("Jacques-Louis David", "David")
    assert _artist_ok("Francisco Goya", "Francisco de Goya y Lucientes")


def test_given_name_language_variants_are_the_same_artist():
    assert _artist_ok("Gerard van Honthorst", "Gerrit van Honthorst")
    assert _artist_ok("Arent de Gelder", "Aert de Gelder")
    assert _artist_ok("Wolf Huber", "Wolfgang Huber")
    assert _artist_ok("Jacob Maris", "Jacobus Hendricus Maris")
    assert _artist_ok("Johann Dominik Bossi", "Giovanni Domenico Bossi")
    assert _artist_ok("Dieric Bouts", "Dirck Bouts")
    assert _artist_ok("Tawaraya Sōtatsu", "Tawara Sōtatsu")


def test_generation_marks_are_not_surnames():
    from src.library_clusters import artist_key
    assert artist_key("Hans Burgkmair I") == "burgkmair"
    assert artist_key("Enoch Wood Perry, Jr") == "perry"
    assert not _artist_ok("Hans Burgkmair I", "Frans Francken I")
    assert _artist_ok("Hans Burgkmair I", "Hans Burgkmair")


def test_alias_table_names_are_the_same_artist():
    assert _artist_ok("Chōbunsai Eishi", "Hosoda Eishi")
    assert _artist_ok("Titian", "Tiziano Vecellio")


def test_brief_drops_candidates_by_another_artist():
    candidates = [_record(1), {**_record(2), "artist": "Imitator of Ada Painter"},
                  {**_record(3), "artist": "Bea Painter"}, _record(4)]
    brief = build_brief(TOPIC, candidates, lambda _id: [])
    assert [c["canonical_id"] for c in brief["candidates"]] == ["nga_1", "nga_4"]


def test_attach_images_writes_small_copies_into_the_run_folder(tmp_path):
    from PIL import Image

    from src.spec_writer import attach_images

    source = tmp_path / "cache" / "nga_1.jpg"
    source.parent.mkdir()
    Image.new("RGB", (3000, 2000), "white").save(source)
    brief = {"candidates": [{"canonical_id": "nga_1"}, {"canonical_id": "nga_2"}]}
    found = attach_images(brief, tmp_path / "run" / "images",
                          lambda card: source if card["canonical_id"] == "nga_1" else None)
    assert found == 1
    copy = Path(brief["candidates"][0]["image_file"])
    assert copy.parent == tmp_path / "run" / "images"
    with Image.open(copy) as im:
        assert max(im.size) == 1200
    assert brief["candidates"][1]["image_file"] == ""  # no image: the writer works from the record


# Work-first lane (backlog #298): off unless ARTFOLIO_WORK_FIRST is set.
def test_work_first_flag_is_off_by_default():
    from src.spec_writer import work_first_enabled

    assert not work_first_enabled({})
    assert not work_first_enabled({"ARTFOLIO_WORK_FIRST": "false"})
    assert work_first_enabled({"ARTFOLIO_WORK_FIRST": "true"})


def test_group_brief_has_cards_and_the_shared_fact():
    from src.spec_writer import group_brief

    group = {"group_id": "wf01", "seed_field": "depicts", "seed_value": "boat", "library_works": 55,
             "works": ["nga_1", "nga_2"]}
    brief = group_brief(group, RECORDS, lambda cid: [])
    assert brief["group"] == {"group_id": "wf01", "shared_record_fact": {"depicts": "boat"}}
    assert [c["canonical_id"] for c in brief["candidates"]] == ["nga_1", "nga_2"]


def test_finish_work_first_draft_carries_an_eligible_topic():
    from src.library_coverage import rotation_eligible
    from src.spec_writer import finish_work_first_draft

    group = {"group_id": "wf01", "seed_field": "depicts", "seed_value": "boat", "library_works": 55, "works": []}
    caption = _spec()["copy"]["caption"].replace("keeps the window on the left", "keeps the boats low")
    draft = {**_spec(caption=caption), "key": "big-sky-01", "group_id": "wf01",
             "topic": {"title_en": "Big sky, low boats", "description_en": "Low horizons."}}
    draft.pop("topic_id")
    done = finish_work_first_draft(draft, group)
    assert done["topic_id"] == "work_first_big-sky-01" == done["topic"]["topic_id"]
    assert done["topic"]["title_en"] == "Big sky, low boats" and rotation_eligible(done["topic"])
    failures = check_spec(done, records=RECORDS, pool_by_id={}, ctx=GateContext(),
                          trusted_topics={done["topic_id"]: done["topic"]})
    assert failures == []  # the floor reads the carried topic the runner built


def test_run_work_first_finishes_drafts_and_uses_up_tried_groups(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    import scripts.spec_writer as cli
    import scripts.work_first_groups as groups_mod

    seen_used = []

    def fake_groups(db, *, count, seed, max_per_field, used, blocked, protected):
        seen_used.append(set(used))
        return {"groups": [{"group_id": "wf01", "seed_field": "depicts", "seed_value": "boat", "library_works": 55,
                            "works": [f"nga_{i}" for i in range(1, 7)]}]}

    monkeypatch.setattr(groups_mod, "library_groups", fake_groups)
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_facts_fn", lambda db: (lambda cid: []))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    monkeypatch.setattr(cli, "local_image_fn", lambda paths, offline: (lambda card: None))
    curated = tmp_path / "curated"
    (curated / "auto").mkdir(parents=True)
    paths = {"db": tmp_path / "db", "curated": curated, "state": tmp_path / "state.json",
             "work_first_used": tmp_path / "state" / "work_first_used.json"}
    run_dir, drafts, briefs = tmp_path / "run", tmp_path / "run" / "drafts", tmp_path / "run" / "briefs"
    drafts.mkdir(parents=True)

    def writer(prompt, *, allowed, cwd):
        assert "wf01" in prompt
        draft = {**_spec(), "key": "big-sky-01", "group_id": "wf01",
                 "topic": {"title_en": "Big sky, low boats", "description_en": "Low horizons."}}
        draft.pop("topic_id")
        (drafts / "big-sky-01.json").write_text(_json.dumps(draft))
        return {"state": "ok"}

    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    out = cli.run_work_first(paths, run_dir, briefs=briefs, drafts=drafts, ref=tmp_path, now=now,
                             offline=True, run_claude_fn=writer)
    assert out["drafts"] == ["big-sky-01"] and out["groups"] == ["depicts=boat"]
    done = _json.loads((drafts / "big-sky-01.json").read_text())
    assert done["topic_id"] == "work_first_big-sky-01" and done["topic"]["selection_criteria"]["search_queries"] == ["boat"]
    assert _json.loads((briefs / "work_first_big-sky-01.json").read_text())["topic"]["title_en"] == "Big sky, low boats"
    cli.run_work_first(paths, run_dir, briefs=briefs, drafts=drafts, ref=tmp_path, now=now, offline=True,
                       run_claude_fn=lambda *a, **k: {"state": "usage_limit"})
    assert seen_used == [set(), {("depicts", "boat")}]  # a tried group is not offered again
    rows = _json.loads(paths["work_first_used"].read_text())
    assert len(rows) == 1  # a writer that could not run uses up no group


def test_run_work_first_ignores_a_key_that_is_not_a_safe_file_name(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    import scripts.spec_writer as cli
    import scripts.work_first_groups as groups_mod

    monkeypatch.setattr(groups_mod, "library_groups", lambda db, **kw: {"groups": [
        {"group_id": "wf01", "seed_field": "depicts", "seed_value": "boat", "library_works": 55,
         "works": [f"nga_{i}" for i in range(1, 7)]}]})
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_facts_fn", lambda db: (lambda cid: []))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    monkeypatch.setattr(cli, "local_image_fn", lambda paths, offline: (lambda card: None))
    (tmp_path / "curated" / "auto").mkdir(parents=True)
    paths = {"db": tmp_path / "db", "curated": tmp_path / "curated", "state": tmp_path / "state.json",
             "work_first_used": tmp_path / "used.json"}
    drafts, briefs = tmp_path / "run" / "drafts", tmp_path / "run" / "briefs"
    drafts.mkdir(parents=True)

    def writer(prompt, *, allowed, cwd):
        for name, key in (("evil.json", "../../escape-01"), ("other-01.json", "mismatch-01")):
            (drafts / name).write_text(_json.dumps({**_spec(), "key": key, "group_id": "wf01", "topic": {}}))
        return {"state": "ok"}

    out = cli.run_work_first(paths, tmp_path / "run", briefs=briefs, drafts=drafts, ref=tmp_path,
                             now=datetime(2026, 12, 16, tzinfo=timezone.utc), offline=True, run_claude_fn=writer)
    assert out["drafts"] == []
    assert not briefs.exists() or not any(briefs.iterdir())
    assert not (tmp_path / "escape-01.json").exists()
    assert [p.name for p in tmp_path.glob("**/work_first_*")] == ["work_first_topics.json"]
    assert _json.loads((tmp_path / "run" / "work_first_topics.json").read_text()) == {}  # nothing trusted


# Automated security review 2026-12-16: a carried topic is trusted only when the runner built it.
def _forged_work_first_draft():
    from src.work_first import work_first_topic

    draft = {**_spec(), "key": "forged-01"}
    draft["topic"] = {**work_first_topic({**draft, "topic": {"title_en": "Anything"}}, seed_value="x",
                                         library_works=40)}
    draft["topic_id"] = draft["topic"]["topic_id"]
    return draft


def test_a_carried_topic_the_runner_did_not_build_fails_the_floor():
    failures = check_spec(_forged_work_first_draft(), records=RECORDS, pool_by_id={}, ctx=GateContext())
    assert failures == ["work_first_topic_untrusted"]


def test_a_carried_topic_must_equal_the_runner_record():
    draft = _forged_work_first_draft()
    trusted = {draft["topic_id"]: {**draft["topic"], "title_en": "What the runner built"}}
    failures = check_spec(draft, records=RECORDS, pool_by_id={}, ctx=GateContext(), trusted_topics=trusted)
    assert failures == ["work_first_topic_untrusted"]
    ok = check_spec(draft, records=RECORDS, pool_by_id={}, ctx=GateContext(),
                    trusted_topics={draft["topic_id"]: dict(draft["topic"])})
    assert "work_first_topic_untrusted" not in ok and "topic_not_eligible" not in ok


def test_embedded_topics_need_the_runner_shape():
    from src.work_first import embedded_topics

    good = {"key": "a-01", "topic_id": "work_first_a-01",
            "topic": {"topic_id": "work_first_a-01", "category": "work_first"}}
    wrong_key = {"key": "b-01", "topic_id": "work_first_a-01",
                 "topic": {"topic_id": "work_first_a-01", "category": "work_first"}}
    wrong_category = {"key": "c-01", "topic_id": "work_first_c-01",
                      "topic": {"topic_id": "work_first_c-01", "category": "shared_motif"}}
    assert [t["topic_id"] for t in embedded_topics([good, wrong_key, wrong_category])] == ["work_first_a-01"]


def test_run_work_first_rebuilds_a_topic_the_writer_forged_and_records_it(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    import scripts.spec_writer as cli
    import scripts.work_first_groups as groups_mod

    monkeypatch.setattr(groups_mod, "library_groups", lambda db, **kw: {"groups": [
        {"group_id": "wf01", "seed_field": "depicts", "seed_value": "boat", "library_works": 55,
         "works": [f"nga_{i}" for i in range(1, 7)]}]})
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_facts_fn", lambda db: (lambda cid: []))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    monkeypatch.setattr(cli, "local_image_fn", lambda paths, offline: (lambda card: None))
    (tmp_path / "curated" / "auto").mkdir(parents=True)
    paths = {"db": tmp_path / "db", "curated": tmp_path / "curated", "state": tmp_path / "state.json",
             "work_first_used": tmp_path / "used.json"}
    run_dir = tmp_path / "run"
    drafts = run_dir / "drafts"
    drafts.mkdir(parents=True)
    forged = {**_forged_work_first_draft(), "key": "sky-01", "group_id": "wf01"}
    forged["topic_id"] = "work_first_sky-01"
    forged["topic"] = {**forged["topic"], "topic_id": "work_first_sky-01", "title_en": "Sky",
                       "category": "work_first", "library_coverage": 40, "selection_criteria": {}}

    def writer(prompt, *, allowed, cwd):
        (drafts / "sky-01.json").write_text(_json.dumps(forged))
        return {"state": "ok"}

    out = cli.run_work_first(paths, run_dir, briefs=run_dir / "briefs", drafts=drafts, ref=tmp_path,
                             now=datetime(2026, 12, 16, tzinfo=timezone.utc), offline=True, run_claude_fn=writer)
    done = _json.loads((drafts / "sky-01.json").read_text())
    assert done["topic"]["selection_criteria"]["search_queries"] == ["boat"]  # the runner's, not the writer's
    assert done["topic"]["library_coverage"] == 40 and out["topics"] == {"work_first_sky-01": done["topic"]}
    assert _json.loads((run_dir / "work_first_topics.json").read_text()) == out["topics"]


def test_check_pending_skips_packaged_specs_and_flags_a_conflict(tmp_path, monkeypatch):
    """2026-12-18: run before a merge, it shows which waiting specs the branch's rules fail."""
    import scripts.spec_writer as cli

    monkeypatch.setattr(cli, "_pool", lambda overlay, pool: [TOPIC])
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))

    def run(case, package_cover, package_works):
        curated = tmp_path / case / "curated"
        (curated / "auto").mkdir(parents=True)
        (curated / "auto" / "painter-01.json").write_text(_json.dumps(_spec()))
        studio = tmp_path / case / "studio"
        _studio_package(studio, "pkg-x", "approved", package_cover, package_works)
        paths = {"overlay": tmp_path / "o.json", "pool": tmp_path / "p.json", "db": tmp_path / "db",
                 "curated": curated, "state": tmp_path / case / "state.json", "briefs_root": tmp_path / "briefs",
                 "studio": studio}
        return {r["key"]: r["failures"] for r in cli.check_pending(paths, offline=True)[0]}

    pins = _spec()["pinned_ids"]
    assert run("own", pins[0], pins[1:]) == {}  # all its works in one package: already packaged
    clash = run("clash", "nga_3", ["nga_7"])  # another package holds one of its works
    assert clash["painter-01"] and any("nga_3" in f for f in clash["painter-01"])


def test_skipped_spec_is_neither_stock_nor_a_lock_until_its_file_changes():
    from src.autopilot import spec_sha
    from src.spec_writer import pending_pinned_ids, taken_topics

    spec = {"key": "birds-01", "topic_id": "t1", "pinned_ids": ["nga_1"]}
    state = {"done": {}, "spec_skipped": {"birds-01": {"sha": spec_sha(spec)}}}
    assert pending_spec_count([spec], state) == 0 and pending_pinned_ids([spec], state) == {}
    assert taken_topics([spec], state) == {"t1"}  # the autopilot holds a skipped spec's topic
    edited = {**spec, "pinned_ids": ["nga_2"]}
    assert pending_spec_count([edited], state) == 1 and pending_pinned_ids([edited], state) == {"nga_2": "birds-01"}


def test_artist_topic_returns_to_the_writer_after_ninety_days():
    from datetime import datetime, timedelta, timezone

    from src.spec_writer import pick_topics

    now = datetime(2027, 4, 1, tzinfo=timezone.utc)
    old = {"key": "painter-01", "topic_id": TOPIC["topic_id"]}

    def picked(days):
        state = {"done": {"painter-01": "p", TOPIC["topic_id"]: "p"},
                 "artist_done_at": {TOPIC["topic_id"]: (now - timedelta(days=days)).isoformat()}}
        return [t["topic_id"] for t in pick_topics(state, [TOPIC], count=1, curated=[old], rotation=(),
                                                   lane_topics=None, now=now)], state

    assert picked(30)[0] == []
    topics, state = picked(91)
    assert topics == [TOPIC["topic_id"]]
    again = {"key": "painter-02", "topic_id": TOPIC["topic_id"]}
    assert pending_spec_count([old, again], {**state, "artist_done_at": {TOPIC["topic_id"]: "2020-01-01T00:00:00+00:00"}}) == 1


def test_topic_term_must_stand_in_the_caption_opening():
    late = _spec()["copy"]["caption"].replace("Ada Painter keeps the window on the left.", "The window is on the left. " * 5)
    assert "caption_hook_lacks_topic_term" in _check(_spec(caption=late))


def test_a_draft_that_is_not_an_object_is_rejected_alone(tmp_path, monkeypatch):
    import scripts.spec_writer as cli

    monkeypatch.setattr(cli, "_pool", lambda overlay, pool: [TOPIC])
    monkeypatch.setattr(cli, "_library", lambda db: (None, RECORDS))
    monkeypatch.setattr(cli, "_blocked_ids", lambda offline: (set(), set(), "offline"))
    (tmp_path / "curated" / "auto").mkdir(parents=True)
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    (drafts / "list-01.json").write_text(_json.dumps([_spec()]))
    (drafts / "painter-01.json").write_text(_json.dumps(_spec()))
    paths = {"overlay": tmp_path / "o", "pool": tmp_path / "p", "db": tmp_path / "db", "curated": tmp_path / "curated",
             "state": tmp_path / "state.json", "briefs_root": tmp_path / "briefs"}
    results, _ = cli.check_drafts(paths, drafts, None, offline=True)
    assert {r["file"]: r["failures"] for r in results} == {"list-01.json": ["invalid_shape"], "painter-01.json": []}
