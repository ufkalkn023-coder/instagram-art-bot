"""Round 4, task 5: em-dashes in every viewer text (K7 display normalization) and a per-work
fact check of the cover headline and subtitle claims (age, date, technique, number).

A claim a work contradicts blocks the package; a claim the records cannot settle asks for
review (the owner may override with a reason, as for the selection judge).
"""

from __future__ import annotations

import pytest

from src import cover_fact_check as cfc
from src.artwork_metadata import display_museum_text, display_title
from src.publish_gate import approval_blockers


# --- K7: museum titles at display time ------------------------------------------------------

@pytest.mark.parametrize("raw,shown", [
    ("Gold — Southampton", "Gold, Southampton"),
    ("Gold—Southampton", "Gold, Southampton"),
    ("View of Delft (?) — study", "View of Delft (?), study"),
    ("— Untitled —", "Untitled"),
    ("Plain title", "Plain title"),
])
def test_museum_dashes_become_commas_at_display_time(raw, shown):
    assert display_museum_text(raw) == shown
    assert display_title(raw) == shown


def test_raw_record_is_untouched():
    art = {"title": "Gold — Southampton"}
    display_title(art["title"])
    assert art["title"] == "Gold — Southampton"


# --- em-dash scan over all viewer text ------------------------------------------------------

def _manifest(**over):
    base = {
        "copy_bundle": {"cover_headline": "Moonlight on Water", "cover_subtitle": "Six night scenes"},
        "cover_artwork": {"canonical_id": "a", "title": "Night — Harbour", "artist": "Jan Both", "year": "1650"},
        "artworks": [{"canonical_id": "b", "title": "Moon—rise", "artist": "Aert van der Neer", "year": "1660"}],
        "caption": "Two painters watch the moon.",
    }
    base.update(over)
    return base


def test_museum_title_dashes_do_not_count_because_display_normalizes_them():
    assert cfc.viewer_text_dash_violations(_manifest()) == []


@pytest.mark.parametrize("field", ["cover_headline", "cover_subtitle"])
def test_em_dash_in_cover_copy_is_reported(field):
    manifest = _manifest()
    manifest["copy_bundle"][field] = "Moon — Water"
    assert [v["field"] for v in cfc.viewer_text_dash_violations(manifest)] == [field]


def test_em_dash_in_caption_is_reported():
    manifest = _manifest(caption="The moon — again.")
    assert [v["field"] for v in cfc.viewer_text_dash_violations(manifest)] == ["caption"]


def test_scan_reads_every_viewer_field():
    fields = {v["field"] for v in cfc.viewer_texts(_manifest())}
    assert {"cover_headline", "cover_subtitle", "cover_credit", "plaque:1", "plaque:2", "caption"} <= fields


# --- date parsing ------------------------------------------------------------------------

@pytest.mark.parametrize("text,lo,hi,circa", [
    ("1830/33", 1830, 1833, False),
    ("c. 1830/33", 1830, 1833, True),
    ("c. 1831–33", 1831, 1833, True),
    ("early 1830s", 1830, 1834, False),
    ("1830s", 1830, 1839, False),
    ("c. 1834", 1834, 1834, True),
    ("1650", 1650, 1650, False),
    ("15th century", 1400, 1499, False),
])
def test_date_span(text, lo, hi, circa):
    span = cfc.date_span(text)
    assert (span.lo, span.hi, span.circa) == (lo, hi, circa)


# --- age claims (Hokusai, born 1760) --------------------------------------------------------

HOKUSAI_DATES = ["1830/33", "early 1830s", "c. 1830/33", "c. 1831–33", "c. 1833/34", "c. 1834"]


def _hokusai(dates, headline="He Made These Prints After Turning 70"):
    works = [{"canonical_id": f"h{i}", "title": f"Print {i}", "artist": "Katsushika Hokusai", "year": d,
              "medium": "Color woodblock print; oban",
              "description": "Katsushika Hokusai (1760-1849) is considered one of the greatest artists." if i == 0 else ""}
             for i, d in enumerate(dates)]
    return {"copy_bundle": {"cover_headline": headline}, "cover_artwork": works[0], "artworks": works[1:]}


def test_hokusai_age_claim_is_uncertain_for_ranges_that_touch_1830():
    report = cfc.check_cover_claims(_hokusai(HOKUSAI_DATES))
    age = [c for c in report["claims"] if c["kind"] == "age"]
    assert len(age) == 1 and age[0]["status"] == "unsure"
    by_work = {w["canonical_id"]: w["status"] for w in age[0]["works"]}
    assert by_work == {"h0": "unsure", "h1": "unsure", "h2": "unsure", "h3": "unsure", "h4": "ok", "h5": "ok"}
    assert report["errors"] == [] and report["needs_review"] is True


def test_a_print_made_before_seventy_fails_the_age_claim():
    report = cfc.check_cover_claims(_hokusai(["1823", "c. 1834"]))
    assert report["errors"] and report["errors"][0]["kind"] == "age"


def test_age_claim_without_a_birth_year_is_uncertain():
    manifest = _hokusai(["1834"])
    manifest["cover_artwork"]["description"] = ""
    age = [c for c in cfc.check_cover_claims(manifest)["claims"] if c["kind"] == "age"][0]
    assert age["status"] == "unsure" and age["works"][0]["detail"] == "birth_year_unknown"


# --- technique, number and date claims ------------------------------------------------------

def _panels(headline, media):
    works = [{"canonical_id": f"p{i}", "title": f"Madonna {i}", "artist": "Sienese Painter", "year": "1350",
              "medium": m} for i, m in enumerate(media)]
    return {"copy_bundle": {"cover_headline": headline}, "cover_artwork": works[0], "artworks": works[1:]}


def test_unsupported_surface_technique_asks_for_review_not_a_block():
    report = cfc.check_cover_claims(_panels("Punched Gold Grounds", ["tempera and gold on panel"] * 3))
    kinds = {(c["kind"], c["term"]): c["status"] for c in report["claims"]}
    assert kinds[("technique", "punched")] == "unsure"
    assert kinds[("technique", "gold")] == "ok"
    assert report["errors"] == []


def test_supported_surface_technique_passes():
    media = ["tempera and gold on panel; punched and tooled haloes"] * 2
    report = cfc.check_cover_claims(_panels("Punched Gold Grounds", media))
    assert all(c["status"] == "ok" for c in report["claims"])


def test_wrong_medium_claim_blocks():
    report = cfc.check_cover_claims(_panels("Woodblock Saints", ["oil on canvas", "oil on canvas"]))
    assert report["errors"] and report["errors"][0]["kind"] == "technique"


def test_count_of_carousel_works_must_match():
    report = cfc.check_cover_claims(_panels("Five Paintings of the Madonna", ["tempera"] * 6))
    assert report["errors"] and report["errors"][0]["kind"] == "number"
    assert cfc.check_cover_claims(_panels("Six Paintings of the Madonna", ["tempera"] * 6))["errors"] == []


def test_series_title_numbers_are_not_counts():
    manifest = _hokusai(["c. 1834"], headline="Beyond Thirty-Six Views of Mount Fuji")
    manifest["cover_artwork"]["title"] = "Fuji from Thirty-six Views of Mount Fuji"
    assert [c for c in cfc.check_cover_claims(manifest)["claims"] if c["kind"] == "number"] == []


def test_year_claim_no_work_matches_blocks_and_partial_match_asks_review():
    assert cfc.check_cover_claims(_panels("Painted in 1890", ["tempera"] * 2))["errors"]
    manifest = _panels("Painted in the 1350s", ["tempera"] * 2)
    manifest["artworks"][0]["year"] = "1420"
    report = cfc.check_cover_claims(manifest)
    assert report["errors"] == [] and report["needs_review"] is True


def test_headline_without_verifiable_claims_is_clean():
    report = cfc.check_cover_claims(_panels("Mothers in Gold Light", ["tempera and gold"]))
    assert report["needs_review"] is False and report["errors"] == []


# --- gate and approvability -----------------------------------------------------------------

def test_cover_claim_uncertainty_is_an_overridable_review_blocker():
    manifest = _hokusai(HOKUSAI_DATES)
    blockers = approval_blockers(manifest)
    assert [b["code"] for b in blockers] == ["review_required"]
    assert any(r.startswith("cover_claim_unsure:age") for r in blockers[0]["reasons"])
    manifest["review_override"] = {"reason": "Series began 1830, after his birthday in late 1760.",
                                   "review_reasons": blockers[0]["reasons"]}
    assert approval_blockers(manifest) == []


def test_gate_blocks_cover_claim_errors_and_em_dashes(monkeypatch):
    from src import publish_gate as pg
    monkeypatch.setattr(pg, "classify_package", lambda m, model_policy: {
        "technical_status": "passed", "editorial_qa_passed": True, "model_status": "used",
        "editorial_status": "ready", "copy_origin": "model"})
    monkeypatch.setattr(pg, "check_caption_facts", lambda m: type("R", (), {"to_dict": lambda self: {"errors": []}})())
    ok = pg.evaluate_publish_gate(_hokusai(["c. 1834"]))
    assert ok["passed"] is True and ok["cover_fact_check"]["errors"] == []
    bad = pg.evaluate_publish_gate(_hokusai(["1823"]))
    assert bad["passed"] is False and "editorial_blocked" in bad["blocking_statuses"]
    dashed = _hokusai(["c. 1834"], headline="Fuji — Again")
    gate = pg.evaluate_publish_gate(dashed)
    assert gate["passed"] is False and gate["viewer_text_dashes"][0]["field"] == "cover_headline"
