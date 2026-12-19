"""Autonomous approval gate: a package that fails any owner rule is never approved."""
import copy

import pytest

from src.autonomous_gate import GateContext, evaluate_autonomous_gate, failure_category, split_caption

SAFE = {"qe_monograph_plate"}


def _art(cid, title, artist, date, museum, *, licence="CC0-1.0"):
    return {
        "canonical_id": cid, "id": cid, "title": title, "artist": artist, "date": date, "year": date,
        "museum": museum, "rights_state": "verified_open_usable", "is_public_domain": True,
        "rights_status": "CONFIRMED_PUBLIC_DOMAIN", "image_license": licence, "license": licence,
    }


def passing_manifest():
    cover = _art("cleveland_311773", "Violin Player with a Wine Glass", "Dirck van Baburen", "1623",
                 "Cleveland Museum of Art")
    inner = [
        _art("met_435844", "The Musicians", "Caravaggio", "1597", "The Metropolitan Museum of Art"),
        _art("nga_46434", "The Lute Player", "Orazio Gentileschi", "c. 1612/1620", "National Gallery of Art"),
        _art("met_439933", "Lute Player", "Valentin de Boulogne", "ca. 1625–26", "The Metropolitan Museum of Art"),
    ]
    caption = "\n".join([
        "In 1597 Caravaggio painted four boys and a lute in a room in Rome.",
        "",
        "Gentileschi's Lute Player hung in Vienna from 1697 to 1962.",
        "",
        "Dirck van Baburen, Violin Player with a Wine Glass, 1623. Cleveland Museum of Art",
        "Caravaggio, The Musicians, 1597. The Metropolitan Museum of Art",
        "Orazio Gentileschi, The Lute Player, c. 1612/1620. National Gallery of Art",
        "Valentin de Boulogne, Lute Player, ca. 1625–26. The Metropolitan Museum of Art",
        "",
        "#caravaggio #baroque #arthistory",
    ])
    return {
        "id": "pkg-test",
        "caption": caption,
        "cover_artwork": cover,
        "artworks": inner,
        "topic": {"topic_id": "series_barok_01", "title_en": "Caravaggio's musicians",
                  "cover_terms": ["Caravaggio"]},
        "cover_design": {"engine": "cover_lab", "composition_id": "qe_monograph_plate",
                         "crop_mode": "uncropped_plate", "qa_passed": True,
                         "headline": "A song that left Rome",
                         "kicker": "Caravaggio's musicians and the painters who followed them",
                         "subline": "Dirck van Baburen, 1623"},
        "inner_slides": {"slides": [{"slide": f"slide_0{i + 2}.jpg", "design_id": d}
                                    for i, d in enumerate(("A01", "A07", "C02"))]},
        "editorial_quality": {"passed": True, "blocking_reasons": []},
        "preflight": {"passed": True},
        "selection_audit": {"copy_origin": "existing_gemini"},
        "story_similarity": {"blocked": False, "advisory_only": True},
    }


def _gate(manifest, **ctx):
    return evaluate_autonomous_gate(manifest, GateContext(safe_composition_ids=SAFE, **ctx))


def test_reference_package_passes():
    result = _gate(passing_manifest())
    assert result.passed, result.failures
    assert all(result.checks.values())


def _mutate(path, value):
    manifest = passing_manifest()
    target = manifest
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return manifest


@pytest.mark.parametrize("path,value,code", [
    (("artworks", 0, "museum"), "Mauritshuis", "rights_non_commercial_source"),
    (("artworks", 0, "rights_state"), "excluded_licence_unverified", "rights_state_unverified"),
    (("artworks", 0, "is_public_domain"), False, "rights_not_public_domain"),
    (("artworks", 0, "image_license"), "OPEN_ACCESS", "rights_licence_not_cc0_or_pd"),
    (("cover_design", "composition_id"), "cb_vermilion_aperture", "cover_composition_not_contain_safe"),
    (("cover_design", "engine"), "legacy", "cover_not_contain_engine"),
    (("cover_design", "kicker"), "Musicians and the painters who followed", "topic_term_not_on_cover"),
    (("inner_slides", "slides", 1, "design_id"), "A06", "inner_slide_crops"),
    (("story_similarity", "blocked"), True, "story_similarity_blocked"),
    (("editorial_quality", "passed"), False, "editorial_quality_failed"),
    (("selection_audit", "copy_origin"), "offline_template", "template_copy"),
])
def test_each_owner_rule_blocks_approval(path, value, code):
    result = _gate(_mutate(path, value))
    assert not result.passed
    assert any(f.startswith(code) for f in result.failures), result.failures


def _v2_cover(**changes):
    return {"engine": "design_library_v2", "design_id": "V03", "qa_passed": True,
            "headline": "A song that left Rome", "subline": "Caravaggio, The Musicians, 1597", **changes}


def test_v2_cover_that_shows_the_whole_work_passes():
    result = _gate(_mutate(("cover_design",), _v2_cover()))
    assert result.passed, result.failures


@pytest.mark.parametrize("changes,code", [
    ({"design_id": "V06"}, "cover_design_not_contain_safe:V06"),  # tissue over the work
    ({"design_id": "V08"}, "cover_design_not_contain_safe:V08"),  # strips cut from the works
    ({"design_id": "V99"}, "cover_design_not_contain_safe:V99"),
    ({"design_id": None}, "cover_design_not_contain_safe:unknown"),
    ({"qa_passed": None}, "cover_v2_qa_not_passed"),
    ({"subline": "", "headline": "A song that left Rome"}, "topic_term_not_on_cover"),
])
def test_v2_cover_rules_block_approval(changes, code):
    result = _gate(_mutate(("cover_design",), _v2_cover(**changes)))
    assert not result.passed and code in result.failures, result.failures


@pytest.mark.parametrize("bad_line,code", [
    ("Caravaggio painted light — and shadow.", "em_dash"),
    ("Caravaggio painted light - and shadow.", "sentence_dash"),
    ("Caravaggio painted light – and shadow.", "sentence_dash"),
    ("He worked in Rome from 1592-1606.", "numeric_date_range_in_prose"),
    ("A breathtaking room of music.", "banned_cliche"),
])
def test_viewer_text_rules(bad_line, code):
    manifest = passing_manifest()
    manifest["caption"] = bad_line + "\n\n" + manifest["caption"]
    result = _gate(manifest)
    assert any(f.startswith(code) for f in result.failures), result.failures


def test_museum_date_string_must_stay_in_its_original_form():
    manifest = passing_manifest()
    manifest["caption"] = manifest["caption"].replace("ca. 1625–26", "1625 to 1626")
    result = _gate(manifest)
    assert "credit_date_not_original:met_439933" in result.failures


def test_credit_date_ranges_are_not_prose():
    prose, credits = split_caption(passing_manifest()["caption"], [
        passing_manifest()["cover_artwork"], *passing_manifest()["artworks"]])
    assert any("ca. 1625–26" in line for line in credits)
    assert not any("1625" in line for line in prose)


def test_attribution_question_mark_must_be_kept():
    manifest = passing_manifest()
    manifest["artworks"][1]["artist"] = "Orazio Gentileschi (?)"
    result = _gate(manifest)
    assert "attribution_question_mark_dropped" in result.failures
    manifest["caption"] = manifest["caption"].replace("Orazio Gentileschi, The Lute", "Orazio Gentileschi (?), The Lute")
    assert "attribution_question_mark_dropped" not in _gate(manifest).failures


def test_cover_work_must_not_repeat_inside():
    manifest = passing_manifest()
    manifest["artworks"][0] = copy.deepcopy(manifest["cover_artwork"])
    assert "cover_artwork_repeated_inside" in _gate(manifest).failures


def test_repetition_window_and_queue():
    result = _gate(passing_manifest(), recent_published_ids=frozenset({"met_435844"}),
                   queued_ids=frozenset({"nga_46434"}))
    assert "published_within_90_days:met_435844" in result.failures
    assert "already_in_queue:nga_46434" in result.failures


def test_research_brief_sentences_are_not_copied():
    brief = "In 1597 Caravaggio painted four boys and a lute in a room in Rome while he lived there."
    assert "copied_from_research_brief" in _gate(passing_manifest(), research_brief_text=brief).failures
    assert "copied_from_research_brief" not in _gate(
        passing_manifest(), research_brief_text="Caravaggio worked in a dark room with high lamps.").failures


def test_failure_categories_for_the_report():
    assert failure_category("rights_state_unverified:met_1") == "rights"
    assert failure_category("inner_slide_crops:A06") == "image"
    assert failure_category("banned_cliche:delve") == "text"
    assert failure_category("published_within_90_days:x") == "repetition"


def test_curated_barok_01_copy_passes_the_gate_verbatim():
    """The first autonomous package uses the verified file's text and works exactly."""
    import json
    from pathlib import Path

    spec = json.loads(Path("data/autopilot/curated/barok-01.json").read_text())
    assert spec["topic_id"] == "series_barok_01" and spec["order"] == 1
    assert spec["pinned_ids"] == ["cleveland_311773", "met_435844", "nga_46434", "met_439933",
                                  "nga_163184", "nga_144298", "met_437986"]
    manifest = passing_manifest()
    manifest["artworks"] += [
        _art("nga_163184", "The Concert", "Gerrit van Honthorst", "1623", "National Gallery of Art"),
        _art("nga_144298", "Bagpipe Player", "Hendrick ter Brugghen", "1624", "National Gallery of Art"),
        _art("met_437986", "The Denial of Saint Peter", "Caravaggio", "1610", "The Metropolitan Museum of Art"),
    ]
    manifest["inner_slides"]["slides"] = [{"slide": f"slide_0{i + 2}.jpg", "design_id": "A01"} for i in range(6)]
    manifest["caption"] = spec["copy"]["caption"]
    manifest["cover_design"]["headline"] = spec["copy"]["headline"]
    manifest["cover_design"]["kicker"] = spec["copy"]["cover_kicker"]
    manifest["selection_audit"] = {"copy_origin": "manual"}
    manifest["manual_copy"] = {"fields": ["headline", "caption"]}
    manifest["autopilot_curated_copy"] = spec["copy_record"]
    result = _gate(manifest)
    assert result.passed, result.failures


def test_topic_term_in_caption_opening_passes_the_search_check():
    result = _gate(passing_manifest())
    assert result.passed, result.failures
    assert result.checks["search"] is True


def test_caption_opening_without_topic_term_blocks():
    manifest = passing_manifest()
    manifest["caption"] = manifest["caption"].replace(
        "In 1597 Caravaggio painted four boys and a lute in a room in Rome.",
        "Four boys and a lute share one small room in Rome, and the light falls on the youngest one first.",
    )
    result = _gate(manifest)
    assert not result.passed
    assert result.failures == ["caption_hook_lacks_topic_term"]
    assert failure_category("caption_hook_lacks_topic_term") == "search"


def test_topic_term_after_the_preview_blocks_and_accents_fold():
    manifest = passing_manifest()
    filler = ("Four boys and a lute share one small room in Rome, and the light falls on the youngest one first, "
              "then on the lute. ")
    manifest["caption"] = manifest["caption"].replace(
        "In 1597 Caravaggio painted four boys and a lute in a room in Rome.", filler + "Caravaggio painted it.")
    assert _gate(manifest).failures == ["caption_hook_lacks_topic_term"]
    manifest = passing_manifest()
    manifest["topic"]["cover_terms"] = ["Caravàggio"]
    assert _gate(manifest).checks["search"] is True


def test_every_curated_spec_names_its_topic_before_more():
    import json
    from pathlib import Path

    from src.autonomous_gate import search_failures

    pool = json.loads(Path("data/curatorial_topic_pool.json").read_text())
    topics = pool.get("topics", pool) if isinstance(pool, dict) else pool
    by_id = {t.get("topic_id") or t.get("id"): t for t in topics}
    for path in sorted(Path("data/autopilot/curated").glob("*.json")):
        spec = json.loads(path.read_text())
        manifest = {"caption": spec["copy"]["caption"], "topic": by_id.get(spec["topic_id"], {})}
        assert search_failures(manifest) == [], path.name


# Backlog #298: a work-first package's topic fit is judged by the review, so it never passes
# without the review's promote verdict (or inside the spec writer's pre-review build).
def _work_first_manifest():
    manifest = passing_manifest()
    manifest["topic"] = {**manifest["topic"], "topic_id": "work_first_lute-01", "category": "work_first"}
    return manifest


def test_work_first_package_without_a_review_verdict_fails():
    result = _gate(_work_first_manifest())
    assert "work_first_without_review" in result.failures


def test_work_first_package_with_a_promote_verdict_passes():
    manifest = _work_first_manifest()
    manifest["autopilot_curated_copy"] = {"review": {"verdict": "promote"}}
    result = _gate(manifest)
    assert result.passed, result.failures


def test_work_first_package_in_the_pre_review_build_is_not_refused():
    from src.carousel_copy import style_judged_by_review

    with style_judged_by_review(True):
        assert "work_first_without_review" not in _gate(_work_first_manifest()).failures
