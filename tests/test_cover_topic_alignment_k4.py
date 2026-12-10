"""Owner decision K4 (PREF-020, 2026-12-09): title_content_alignment passes when the topic term
appears in the cover headline, the cover subtitle OR the cover credit line; it blocks only when
no field names the topic."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from src.curatorial_relevance import build_topic_profile, cover_names_topic
from src.editorial_quality_gate import evaluate_editorial_quality

PHASE2 = json.loads((Path(__file__).parent / "fixtures" / "phase2_offtopic_carousels.json").read_text(encoding="utf-8"))

ANNUNCIATION = build_topic_profile(PHASE2["annunciation"]["topic"])
REMBRANDT = build_topic_profile({"topic_id": "artist_focus_rembrandt_van_rijn", "category": "artist_focus",
                                 "title_en": "Shadow and Face in Rembrandt's Portraits",
                                 "selection_criteria": {"artist": "Rembrandt van Rijn"}})


def test_term_only_in_headline_passes():
    assert cover_names_topic("Gabriel at the Annunciation Door", ANNUNCIATION, subtitle="", credit_line="Jan Steen, 1658")


def test_term_only_in_subtitle_passes():
    assert cover_names_topic("Doorways, Light and Quiet Shock", ANNUNCIATION,
                             subtitle="Five painters stage the Annunciation", credit_line="Jan Steen, 1658")


def test_term_only_in_credit_line_passes():
    assert cover_names_topic("Gloves, a Fan, and a Single Carnation", REMBRANDT,
                             subtitle="", credit_line="Rembrandt van Rijn, 1634")


def test_term_in_no_field_blocks():
    assert not cover_names_topic("Doorways, Light and Quiet Shock", ANNUNCIATION,
                                 subtitle="VISUAL STUDY", credit_line="Jan Havicksz. Steen, 1658")
    assert not cover_names_topic("Gloves, a Fan, and a Single Carnation", REMBRANDT,
                                 subtitle="", credit_line="Ferdinand Bol, 1650")


def _gate(case: dict, **overrides) -> dict:
    case = copy.deepcopy(case)
    kwargs = dict(cover_family=case["cover_template"], palette=case["palette"],
                  cover_headline=case["cover_headline"], cover_artwork=case["cover_artwork"])
    kwargs.update(overrides)
    return evaluate_editorial_quality(case["topic"], case["artworks"], case["caption"], **kwargs).to_dict()


def test_gate_accepts_the_subtitle_field_and_still_blocks_when_nothing_names_the_topic():
    case = PHASE2["annunciation"]  # headline "Doorways Light and Quiet Shock", credit Jan Steen
    blocked = _gate(case)
    assert blocked["checks"]["title_content_alignment"] is False
    assert any(r.startswith("title_content_alignment") and "subtitle" in r and "credit" in r
               for r in blocked["blocking_reasons"])
    passed = _gate(case, cover_subtitle="Five Ways to Paint the Annunciation")
    assert passed["checks"]["title_content_alignment"] is True


def test_gate_accepts_the_cover_credit_line():
    case = copy.deepcopy(PHASE2["mary_magdalene"])
    case["topic"] = {**case["topic"], "topic_id": "artist_focus_goya", "category": "artist_focus",
                     "title_en": "Candlelight in Goya", "selection_criteria": {"artist": "Francisco de Goya"}}
    report = _gate(case, cover_headline="Contemplation by Candlelight")
    assert report["checks"]["title_content_alignment"] is True  # credit line: "Francisco de Goya, 1819"


def test_gate_headline_only_case_still_passes():
    report = _gate(PHASE2["mary_magdalene"])  # "Mary Magdalene Contemplation by Candlelight"
    assert report["checks"]["title_content_alignment"] is True
