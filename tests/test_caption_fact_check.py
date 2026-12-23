"""Deterministic caption fact check: dates, names, attribution, leaks, unsourced claims."""

from __future__ import annotations

import pytest

from src.caption_fact_check import (
    check_caption_facts,
    extract_date_mentions,
)


# ------------------------------------------------------------------ fixtures
def _work(cid, title, artist, date, medium="Oil on canvas", museum="Art Institute of Chicago", **extra):
    return {
        "id": cid,
        "canonical_id": cid,
        "title": title,
        "artist": artist,
        "date": date,
        "year": date,
        "medium": medium,
        "museum": museum,
        **extra,
    }


WHISTLER = _work("aic_1", "Nocturne: Blue and Gold - Southampton Water", "James McNeill Whistler", "1872")
HOMER = _work(
    "aic_2",
    "The Herring Net",
    "Winslow Homer",
    "1885",
    description="Homer spent time in 1881 in a fishing community in Tynemouth, England.",
)
HARTLEY = _work("aic_3", "Landscape No. 3, Cash Entry Mines, New Mexico", "Marsden Hartley", "1920")
CASSATT = _work("aic_4", "The Child's Bath", "Mary Cassatt", "1893")
WORKS = [WHISTLER, HOMER, HARTLEY]


def _credits(works, cover=None):
    from src.carousel_caption import format_ordered_museum_credits

    block = format_ordered_museum_credits(works)
    if cover is not None:
        block += "\n\nCover: " + format_ordered_museum_credits([cover]).removeprefix("1. ")
    return block


def _caption(prose, works=WORKS, cover=CASSATT, tags="#ArtHistory #Artfolio #MuseumArt"):
    return "\n\n".join([prose, _credits(works), "Which shift stays with you?", tags]) + (
        "\n\nCover: " + _credits([cover]).removeprefix("1. ") if cover is not None else ""
    )


def _caption_tr(prose, works=WORKS, cover=CASSATT):
    text = "\n\n".join([prose, "Eser Künyeleri:\n" + _credits(works), "Hangisi aklınızda kalıyor?"])
    if cover is not None:
        text += "\n\nKapak: " + _credits([cover]).removeprefix("1. ")
    return text


def _manifest(caption, caption_tr="", works=WORKS, cover=CASSATT, **extra):
    manifest = {"caption": caption, "caption_tr": caption_tr, "artworks": list(works), **extra}
    if cover is not None:
        manifest["cover_artwork"] = cover
    return manifest


def _codes(findings):
    return sorted({f["code"] for f in findings})


CLEAN_EN = (
    "Whistler dissolves shoreline and ships into twilight in his 1872 Nocturne, "
    "while Hartley turns a New Mexico mining landscape into bold shapes in 1920."
)
CLEAN_TR = (
    "Whistler 1872 tarihli Nocturne'de kıyıyı ve gemileri alacakaranlığa eritirken, "
    "Hartley 1920'de bir maden manzarasını cesur biçimlere dönüştürüyor."
)


# ------------------------------------------------------------------ date parsing
@pytest.mark.parametrize(
    ("text", "lang", "expected"),
    [
        ("in 1872", "en", [("y", 1872, 1872)]),
        ("in eighteen seventy-two", "en", [("y", 1872, 1872)]),
        ("in nineteen twenty", "en", [("y", 1920, 1920)]),
        ("around sixteen hundred", "en", [("y", 1600, 1600)]),
        ("the 17th century", "en", [("c", 17, 17)]),
        ("a seventeenth-century panel", "en", [("c", 17, 17)]),
        ("the late nineteenth and early twentieth centuries", "en", [("c", 19, 19), ("c", 20, 20)]),
        ("the XVII century", "en", [("c", 17, 17)]),
        ("the 1870s", "en", [("y", 1870, 1879)]),
        ("dated 1880–82", "en", [("y", 1880, 1882)]),
        ("17. yüzyıl", "tr", [("c", 17, 17)]),
        ("XVII. yüzyılda", "tr", [("c", 17, 17)]),
        ("on yedinci yüzyılın sonunda", "tr", [("c", 17, 17)]),
        ("on dokuzuncu yüzyılın sonlarından yirminci yüzyılın başlarına", "tr", [("c", 19, 19), ("c", 20, 20)]),
        ("17. ve 18. yüzyıllarda", "tr", [("c", 17, 17), ("c", 18, 18)]),
        ("1870'lerde", "tr", [("y", 1870, 1879)]),
        ("1872'de", "tr", [("y", 1872, 1872)]),
        ("7. yüzyıl", "tr", [("c", 7, 7)]),
        ("c. 1479\u20131425 BCE", "en", [("y", -1479, -1479), ("y", -1425, -1425)]),
        ("between 1479 and 1425 b.c.", "en", [("y", -1479, -1479), ("y", -1425, -1425)]),
        ("the fifteenth century BCE", "en", [("c", -15, -15)]),
        ("3rd century BCE\u20133rd century CE", "en", [("c", -3, -3), ("c", 3, 3)]),
        ("MÖ 1479\u20131425", "tr", [("y", -1479, -1479), ("y", -1425, -1425)]),
        ("M.Ö. 15. yüzyıl", "tr", [("c", -15, -15)]),
    ],
)
def test_extract_date_mentions_normalizes_years_decades_and_centuries(text, lang, expected):
    assert [m.key for m in extract_date_mentions(text, lang)] == expected


def test_plain_counts_are_not_dates():
    assert extract_date_mentions("explored across 5 verified museum works", "en") == []
    assert extract_date_mentions("5 doğrulanmış müze eseri", "tr") == []


# ------------------------------------------------------------------ clean package
def test_clean_caption_has_no_findings():
    report = check_caption_facts(_manifest(_caption(CLEAN_EN), _caption_tr(CLEAN_TR)))
    assert report.errors == ()
    assert report.unverified == ()
    assert report.passed is True


def test_spelled_out_years_are_checked_like_digits():
    prose = "Whistler dissolves the shore in his eighteen seventy-two Nocturne."
    assert check_caption_facts(_manifest(_caption(prose))).errors == ()
    wrong = "Whistler dissolves the shore in his eighteen ninety-two Nocturne."
    report = check_caption_facts(_manifest(_caption(wrong)))
    assert "date_mismatch" in _codes(report.to_dict()["errors"])


def test_curation_run_record_shape_is_accepted():
    record = {
        "caption_en": _caption(CLEAN_EN),
        "caption_tr": _caption_tr(CLEAN_TR),
        "works": [{"slot": "cover", **CASSATT}] + [{"slot": f"inner_{i}", **w} for i, w in enumerate(WORKS, 1)],
    }
    report = check_caption_facts(record)
    assert report.errors == ()


# ------------------------------------------------------------------ dates
def test_turkish_century_mistranslation_is_a_hard_error():
    en = "These works span the 19th century and the early 20th century."
    tr = "Bu eserler 9. yüzyılı ve 20. yüzyılın başını kapsıyor."
    report = check_caption_facts(_manifest(_caption(en), _caption_tr(tr)))
    errors = report.to_dict()["errors"]
    assert "tr_en_date_mismatch" in _codes(errors)
    assert any(f["lang"] == "tr" and "9" in f["detail"] for f in errors)


def test_roman_and_ordinal_forms_count_as_the_same_century():
    en = "Both belong to the nineteenth century."
    tr = "İkisi de XIX. yüzyıla ait."
    assert check_caption_facts(_manifest(_caption(en), _caption_tr(tr))).errors == ()


@pytest.mark.parametrize("prose, codes", [
    ("Relief of Hatshepsut was carved in the fifteenth century BCE.", []),
    ("Relief of Hatshepsut was carved around 1450 BCE.", []),
    ("Relief of Hatshepsut was carved in the fifteenth century.", ["century_mismatch"]),
    ("Relief of Hatshepsut was carved in 1450.", ["date_mismatch"]),
    ("Relief of Hatshepsut was carved in the thirteenth century BCE.", ["century_mismatch"]),
])
def test_a_bce_work_is_not_a_work_of_the_same_ce_century(prose, codes):
    work = _work("cleveland_101382", "Relief of Hatshepsut", "Unknown Artist", "c. 1479\u20131425 BCE", medium="limestone")
    report = check_caption_facts(_manifest(_caption(prose, works=[work], cover=None), works=[work], cover=None))
    assert _codes(report.to_dict()["errors"]) == codes


def test_a_credit_that_drops_the_era_is_an_error():
    work = _work("cleveland_101382", "Relief of Hatshepsut", "Unknown Artist", "c. 1479\u20131425 BCE", medium="limestone")
    caption = _caption("A king in stone.", works=[work], cover=None)
    assert _codes(check_caption_facts(_manifest(caption, works=[work], cover=None)).to_dict()["errors"]) == []
    report = check_caption_facts(_manifest(caption.replace(" BCE", ""), works=[work], cover=None))
    assert _codes(report.to_dict()["errors"]) == ["credit_date_mismatch"]


def test_century_boundary_year_accepts_both_conventions():
    work = _work("x_1", "View of Haarlem", "Jacob van Ruisdael", "1600")
    report = check_caption_facts(
        _manifest(_caption("A 17th-century view of Haarlem.", works=[work], cover=None), works=[work], cover=None)
    )
    assert report.errors == ()


def test_date_bound_to_a_work_title_must_match_its_metadata():
    prose = "Whistler dissolves shoreline and ships into twilight in his 1885 Nocturne."
    report = check_caption_facts(_manifest(_caption(prose)))
    errors = report.to_dict()["errors"]
    assert _codes(errors) == ["date_mismatch"]
    assert "1885" in errors[0]["detail"]


def test_year_from_the_work_own_description_is_grounded():
    prose = "Homer spent 1881 in Tynemouth before painting The Herring Net."
    report = check_caption_facts(_manifest(_caption(prose)))
    assert report.errors == ()
    assert report.unverified == ()


def test_unbound_unsourced_year_is_unverified_not_blocking():
    prose = "The revolutions of 1848 changed how painters saw the street."
    report = check_caption_facts(_manifest(_caption(prose)))
    assert report.errors == ()
    assert "unsourced_date" in _codes(report.to_dict()["unverified"])


def test_turkish_year_absent_from_english_and_sources_is_a_hard_error():
    tr = "Whistler 1827 tarihli Nocturne'de kıyıyı eritiyor."
    report = check_caption_facts(_manifest(_caption(CLEAN_EN), _caption_tr(tr)))
    assert "tr_en_date_mismatch" in _codes(report.to_dict()["errors"])


def test_approximate_dates_get_a_small_tolerance():
    work = _work("x_2", "The Wounded Monkey", "Dasavanta", "c. 1560", medium="gum tempera on paper")
    prose = "Dasavanta painted The Wounded Monkey around 1562."
    report = check_caption_facts(_manifest(_caption(prose, works=[work], cover=None), works=[work], cover=None))
    assert report.errors == ()


# ------------------------------------------------------------------ credits
def test_credit_line_with_wrong_date_is_a_hard_error():
    caption = _caption(CLEAN_EN).replace("Southampton Water, 1872", "Southampton Water, 1827")
    report = check_caption_facts(_manifest(caption))
    assert "credit_date_mismatch" in _codes(report.to_dict()["errors"])


def test_credit_line_with_wrong_artist_is_a_hard_error():
    caption = _caption(CLEAN_EN).replace("2. Winslow Homer,", "2. John Singer Sargent,")
    report = check_caption_facts(_manifest(caption))
    assert "credit_artist_mismatch" in _codes(report.to_dict()["errors"])


def test_turkish_credits_are_checked_too():
    tr = _caption_tr(CLEAN_TR).replace("The Herring Net, 1885", "The Herring Net, 1855")
    report = check_caption_facts(_manifest(_caption(CLEAN_EN), tr))
    errors = report.to_dict()["errors"]
    assert any(f["code"] == "credit_date_mismatch" and f["lang"] == "tr" for f in errors)


def test_wrong_museum_in_credit_is_flagged_for_review():
    caption = _caption(CLEAN_EN).replace(
        "1920, Oil on canvas, Art Institute of Chicago", "1920, Oil on canvas, Metropolitan Museum of Art"
    )
    report = check_caption_facts(_manifest(caption))
    assert "credit_museum_mismatch" in _codes(report.to_dict()["unverified"])


# ------------------------------------------------------------------ artists
def test_title_credited_to_the_wrong_artist_in_prose_is_a_hard_error():
    prose = "Hartley's The Herring Net shows two fishermen at work."
    report = check_caption_facts(_manifest(_caption(prose)))
    assert "wrong_artist" in _codes(report.to_dict()["errors"])


def test_title_with_the_right_artist_passes():
    prose = "Homer's The Herring Net shows two fishermen at work."
    assert check_caption_facts(_manifest(_caption(prose))).errors == ()


# ------------------------------------------------------------------ attribution qualifiers
ATTRIBUTED = _work("x_3", "Portrait of an Old Man", "Attributed to Rembrandt van Rijn", "1650", museum="Rijksmuseum")


def _attr_manifest(prose, artist_field=ATTRIBUTED, tr=""):
    return _manifest(_caption(prose, works=[artist_field], cover=None), tr, works=[artist_field], cover=None)


def test_attribution_qualifier_must_survive_in_the_credit_line():
    caption = _caption("A quiet study of age.", works=[ATTRIBUTED], cover=None).replace(
        "1. Attributed to Rembrandt van Rijn,", "1. Rembrandt van Rijn,"
    )
    report = check_caption_facts(_manifest(caption, works=[ATTRIBUTED], cover=None))
    assert "attribution_qualifier_dropped" in _codes(report.to_dict()["errors"])


def test_attributed_work_presented_as_certain_in_prose_is_a_hard_error():
    report = check_caption_facts(_attr_manifest("Rembrandt painted this old man with heavy impasto."))
    assert "attribution_qualifier_dropped" in _codes(report.to_dict()["errors"])


def test_hedged_prose_keeps_the_attribution():
    report = check_caption_facts(_attr_manifest("This old man, attributed to Rembrandt, is built from heavy impasto."))
    assert report.errors == ()


def test_turkish_prose_needs_the_hedge_as_well():
    tr = "Rembrandt bu yaşlı adamı kalın boyayla resmetti."
    report = check_caption_facts(_attr_manifest("This old man, attributed to Rembrandt, is built from impasto.", tr=tr))
    errors = report.to_dict()["errors"]
    assert any(f["code"] == "attribution_qualifier_dropped" and f["lang"] == "tr" for f in errors)
    ok_tr = "Rembrandt'a atfedilen bu yaşlı adam portresi kalın boyayla kurulmuş."
    ok = check_caption_facts(_attr_manifest("This old man, attributed to Rembrandt, is built from impasto.", tr=ok_tr))
    assert ok.errors == ()


@pytest.mark.parametrize(
    "artist",
    [
        "Workshop of Peter Paul Rubens",
        "Copy after Titian",
        "Circle of Rembrandt van Rijn",
        "Rembrandt van Rijn (workshop of)",
        "Pieter Neefs the Younger; workshop",
    ],
)
def test_qualifier_variants_are_detected_in_metadata(artist):
    work = _work("x_4", "A Church Interior", artist, "1650")
    caption = "\n\n".join(["A quiet interior.", "1. Some Painter, A Church Interior, 1650, Oil on canvas, Art Institute of Chicago"])
    report = check_caption_facts(_manifest(caption, works=[work], cover=None))
    assert "attribution_qualifier_dropped" in _codes(report.to_dict()["errors"])


# ------------------------------------------------------------------ leaks
@pytest.mark.parametrize(
    "leak",
    [
        "Primary subject: 'hands' in title.",
        "Package pkg-c12c7948 is ready.",
        "See aic_25865 for details.",
        "A painting by {artist}.",
        "Flagged date_approximate by research.",
        "QA warning: cover needs review.",
        "Note to editor: check the date.",
        "Here is the caption you asked for.",
        "Includes people, weather/seasons, and oil paint (paint).",
    ],
)
def test_system_notes_placeholders_and_ids_are_leaks(leak):
    report = check_caption_facts(_manifest(_caption(CLEAN_EN + " " + leak), _caption_tr(CLEAN_TR)))
    assert "leak" in _codes(report.to_dict()["errors"])


@pytest.mark.parametrize(
    "leak",
    [
        "Küratöryel bağlam notu: c. 1868 tarihli. Birincil özne: 'hands' in eser adı.",
        "Sistem notu: kapak yeniden üretilmeli.",
    ],
)
def test_turkish_system_notes_are_leaks(leak):
    report = check_caption_facts(_manifest(_caption(CLEAN_EN), _caption_tr(CLEAN_TR + " " + leak)))
    errors = report.to_dict()["errors"]
    assert any(f["code"] == "leak" and f["lang"] == "tr" for f in errors)


def test_long_verbatim_curator_note_is_raw_research_leak():
    note = (
        "Long inspired by the sea, Winslow Homer spent time in a fishing community in Tynemouth, England, "
        "and the experience fundamentally changed his life and his work for the rest of his career."
    )
    homer = {**HOMER, "description": note}
    report = check_caption_facts(_manifest(_caption(note, works=[WHISTLER, homer, HARTLEY]), works=[WHISTLER, homer, HARTLEY]))
    assert "leak" in _codes(report.to_dict()["errors"])


# ------------------------------------------------------------------ unsourced claims
def test_unsourced_proper_noun_and_number_are_unverified():
    prose = "Whistler showed the Nocturne to Ruskin, who sued him over 200 guineas."
    report = check_caption_facts(_manifest(_caption(prose)))
    assert report.errors == ()
    unverified = report.to_dict()["unverified"]
    assert "unsourced_claim" in _codes(unverified)
    assert any("Ruskin" in f["detail"] for f in unverified)


def test_sourced_names_and_package_counts_are_not_flagged():
    prose = "Three works trace Homer's months in Tynemouth, England, and Hartley's New Mexico."
    assert check_caption_facts(_manifest(_caption(prose))).unverified == ()


def test_unsourced_medium_claim_is_unverified():
    prose = "Whistler built the Nocturne in thin layers of tempera."
    report = check_caption_facts(_manifest(_caption(prose)))
    assert "unsourced_medium" in _codes(report.to_dict()["unverified"])


def test_research_context_curator_notes_ground_claims():
    prose = "Cassatt tilts the floor so the picture plane feels shallow."
    context = {
        "works": [
            {
                "canonical_id": "aic_4",
                "curator_notes": [{"text": "The steep angle from above creates a shallow picture plane."}],
            }
        ]
    }
    report = check_caption_facts(_manifest(_caption(prose), research_context=context))
    assert report.unverified == ()


def test_empty_captions_produce_no_findings():
    report = check_caption_facts({"artworks": WORKS})
    assert report.errors == () and report.unverified == ()


def test_nordic_letters_fold_for_name_matching():
    from src.caption_fact_check import fold

    assert fold("Christen Købke") == "christen kobke"
    assert fold("Vilhelm Hammershøi") == "vilhelm hammershoi"
    work = _work("smk_1", "View of Lake Sortedam", "Christen Købke", "1838", museum="Statens Museum for Kunst")
    prose = "Christen Kobke paints a quiet lake under pale light."
    report = check_caption_facts(_manifest(_caption(prose, works=[work], cover=None), works=[work], cover=None))
    assert report.unverified == ()


# Owner decision K1 (2026-12-09): the museum's "(?)" stays in the credit verbatim; prose
# states the doubt in words. A dropped mark is a hard error (overrides the Phase 10 rule).
JDC = _work("smk_2", "Roman Ruins and Gravemonuments", "Monogrammist JDC(?)", "1749-1848",
            museum="Statens Museum for Kunst")
VOIS = _work("stadel_1", "Portrait of a Scholar", "Ary de Vois (?)", "1660", museum="Städel Museum")


def test_credit_block_keeps_the_uncertainty_mark_and_passes():
    caption = "\n\n".join(["Ruins under a pale sky.", _credits([JDC])])
    assert "Monogrammist JDC(?)" in caption
    report = check_caption_facts(_manifest(caption, works=[JDC], cover=None))
    assert "attribution_uncertainty_dropped" not in _codes(report.to_dict()["errors"])
    assert "attribution_uncertainty_dropped" not in _codes(report.to_dict()["unverified"])


def test_uncertainty_mark_dropped_from_a_credit_is_a_hard_error():
    caption = "\n\n".join(["Ruins under a pale sky.", _credits([JDC]).replace("JDC(?)", "JDC")])
    report = check_caption_facts(_manifest(caption, works=[JDC], cover=None))
    assert "attribution_uncertainty_dropped" in _codes(report.to_dict()["errors"])
    assert not report.passed


def test_credit_that_rewords_the_mark_still_drops_it():
    caption = "\n\n".join(["Ruins under a pale sky.", _credits([JDC]).replace("JDC(?)", "possibly JDC")])
    report = check_caption_facts(_manifest(caption, works=[JDC], cover=None))
    assert "attribution_uncertainty_dropped" in _codes(report.to_dict()["errors"])


def test_turkish_credit_without_the_mark_is_a_hard_error():
    en = "\n\n".join(["Ruins under a pale sky.", _credits([JDC])])
    tr = "\n\n".join(["Soluk gök altında harabeler.", "Eser Künyeleri:\n" + _credits([JDC]).replace("JDC(?)", "JDC")])
    report = check_caption_facts(_manifest(en, caption_tr=tr, works=[JDC], cover=None))
    errors = report.to_dict()["errors"]
    assert any(f["code"] == "attribution_uncertainty_dropped" and f["lang"] == "tr" for f in errors)


def test_prose_naming_an_uncertain_artist_as_certain_is_a_hard_error():
    caption = "\n\n".join(["Ary de Vois paints a scholar lost in a book.", _credits([VOIS])])
    report = check_caption_facts(_manifest(caption, works=[VOIS], cover=None))
    assert "attribution_uncertainty_dropped" in _codes(report.to_dict()["errors"])


@pytest.mark.parametrize(
    "prose",
    [
        "Attributed to Ary de Vois, this scholar is lost in a book.",
        "The portrait is given to Ary de Vois, though the attribution remains uncertain.",
    ],
)
def test_prose_that_states_the_doubt_in_words_passes(prose):
    caption = "\n\n".join([prose, _credits([VOIS])])
    report = check_caption_facts(_manifest(caption, works=[VOIS], cover=None))
    assert "attribution_uncertainty_dropped" not in _codes(report.to_dict()["errors"])


# ------------------------------------------------------------------ calibration regressions (real captions)
def test_hyphen_spacing_in_a_credit_title_is_not_a_title_mismatch():
    caption = _caption(CLEAN_EN).replace("Blue and Gold - Southampton", "Blue and Gold-Southampton")
    assert "credit_title_mismatch" not in _codes(check_caption_facts(_manifest(caption)).to_dict()["unverified"])


def test_approximate_prose_date_near_a_work_date_is_grounded():
    prose = "Hartley returned to the desert around 1918 with a new palette."
    assert "unsourced_date" not in _codes(check_caption_facts(_manifest(_caption(prose))).to_dict()["unverified"])


def test_calendar_units_are_not_unsourced_numbers():
    prose = "Hartley, Homer and Whistler worked across the same twelve months of light."
    assert check_caption_facts(_manifest(_caption(prose))).unverified == ()


def test_names_split_by_punctuation_are_reported_separately():
    prose = "Returning home to Aix-en-Provence, Homer used the sea to rethink space."
    found = check_caption_facts(_manifest(_caption(prose))).to_dict()["unverified"]
    assert any("Aix-en-Provence" in f["detail"] and "Homer" not in f["detail"] for f in found)


def test_leaked_catalogue_sentence_is_not_also_reported_as_unsourced():
    prose = "Museum catalogue records tag 3 of these works with Venice and Grand Canal."
    report = check_caption_facts(_manifest(_caption(prose))).to_dict()
    assert "leak" in _codes(report["errors"])
    assert "unsourced_claim" not in _codes(report["unverified"])


def test_turkish_medium_that_contradicts_metadata_is_flagged():
    work = _work("mia_9", "Mount Fuji in Winter", "Shibata Zeshin", "1870", medium="Hanging scroll; ink on paper")
    tr = "Shibata Zeshin Fuji Dağı'nı soluk ipek ve ölçülü mürekkebe indirger."
    report = check_caption_facts(
        _manifest(_caption("Zeshin reduces Fuji to pale ink.", works=[work], cover=None), tr, works=[work], cover=None)
    )
    assert any(f["code"] == "unsourced_medium" and f["lang"] == "tr" for f in report.to_dict()["unverified"])


def test_spelled_out_year_words_are_not_unsourced_numbers():
    prose = "Whistler dissolves the shore in his eighteen seventy-two Nocturne, and Hartley follows in nineteen twenty."
    assert check_caption_facts(_manifest(_caption(prose))).unverified == ()


def test_common_museum_short_names_are_grounded():
    met = {**WHISTLER, "museum": "The Metropolitan Museum of Art"}
    caption = _caption("In the Met's twilight Nocturne, Whistler blurs the shore.", works=[met], cover=None)
    report = check_caption_facts(_manifest(caption, works=[met], cover=None))
    assert "unsourced_claim" not in _codes(report.to_dict()["unverified"])


def test_a_range_inside_a_note_grounds_only_its_end_years():
    hals = _work(
        "cma_5",
        "Portrait of a Woman, probably Aeltje Dircksdr. Pater",
        "Frans Hals",
        "1638",
        description="The sitter has been identified as Aeltje Dircksdr. Pater (1597–1678).",
        movement="1651 to 1700",
    )
    prose = "Hals finished Portrait of a Woman in 1675."
    report = check_caption_facts(_manifest(_caption(prose, works=[hals], cover=None), works=[hals], cover=None))
    assert "date_mismatch" in _codes(report.to_dict()["errors"])
    ok = "The sitter of Portrait of a Woman lived until 1678."
    assert check_caption_facts(_manifest(_caption(ok, works=[hals], cover=None), works=[hals], cover=None)).errors == ()


def test_abbreviations_and_initials_do_not_split_sentences():
    campo = _work("nga_7", "The Campo di SS. Giovanni e Paolo, Venice", "Bernardo Bellotto", "1743/1747")
    prose = "The Campo di SS. Giovanni e Paolo dates from 1787."
    report = check_caption_facts(_manifest(_caption(prose, works=[campo], cover=None), works=[campo], cover=None))
    assert "date_mismatch" in _codes(report.to_dict()["errors"])


# ------------------------------------------------------------------ shared titles, provenance (2026-12-11)
GENTILESCHI = _work("nga_46434", "The Lute Player", "Orazio Gentileschi", "c. 1612/1620", museum="National Gallery of Art")
VALENTIN = _work("met_439933", "Lute Player", "Valentin de Boulogne", "ca. 1625–26",
                 museum="The Metropolitan Museum of Art")


def _lute_manifest(prose):
    works = [GENTILESCHI, VALENTIN]
    return _manifest(_caption(prose, works=works, cover=None), works=works, cover=None)


def test_possessive_artist_resolves_a_title_shared_by_two_works():
    result = check_caption_facts(_lute_manifest("Gentileschi's Lute Player keeps a single musician at the table."))
    assert "wrong_artist" not in _codes(result.to_dict()["errors"])


def test_possessive_naming_neither_artist_is_still_wrong_artist():
    result = check_caption_facts(_lute_manifest("Caravaggio's Lute Player keeps a single musician at the table."))
    assert "wrong_artist" in _codes(result.to_dict()["errors"])


def test_provenance_date_is_reported_not_blocking():
    prose = "Gentileschi's Lute Player hung in the Liechtenstein collection in Vienna from 1697 to 1962."
    result = check_caption_facts(_lute_manifest(prose)).to_dict()
    assert result["passed"] is True
    assert "date_mismatch" not in _codes(result["errors"])
    assert "unsourced_date" in _codes(result["unverified"])


def test_creation_date_outside_the_work_still_blocks():
    result = check_caption_facts(_lute_manifest("Gentileschi painted his Lute Player in 1700 for a patron."))
    assert "date_mismatch" in _codes(result.to_dict()["errors"])


# ------------------------------------------------------------------ museum possessives (2026-12-17)
CALM_SEA = _work("met_436004", "The Calm Sea", "Gustave Courbet", "1869", museum="The Metropolitan Museum of Art")
ETRETAT = _work("cma_1", "Cliff at Étretat", "Gustave Courbet", "1869", museum="Cleveland Museum of Art")
MANET_LILIES = _work("x_1", "Water Lilies", "Édouard Manet", "1869", museum="Musée Marmottan Monet")
MONET_BRIDGE = _work("x_2", "The Japanese Footbridge", "Claude Monet", "1899", museum="Musée Marmottan Monet")


def _courbet_errors(prose, works=(CALM_SEA, ETRETAT)):
    works = list(works)
    return _codes(check_caption_facts(_manifest(_caption(prose, works=works, cover=None), works=works, cover=None))
                  .to_dict()["errors"])


@pytest.mark.parametrize("prose", [
    "Courbet painted the view in the Met's Calm Sea on the Normandy coast in 1869.",
    "Cleveland's Cliff at Étretat shows the same coast in 1869.",
    "In Cleveland's Cliff at Étretat the rock fills the frame.",
    "The Louvre's Calm Sea is not the one in New York.",
    "The Art Institute's Calm Sea is a different canvas.",
])
def test_possessive_naming_the_holding_museum_is_not_an_artist(prose):
    assert "wrong_artist" not in _courbet_errors(prose)


def test_possessive_naming_another_artist_is_still_wrong_artist():
    assert "wrong_artist" in _courbet_errors("Monet's Calm Sea hangs in New York.")


def test_artist_named_in_a_museum_name_is_still_wrong_artist():
    errors = _courbet_errors("Monet's Water Lilies opens the series.", works=(MANET_LILIES, MONET_BRIDGE))
    assert "wrong_artist" in errors
