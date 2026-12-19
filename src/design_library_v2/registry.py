"""The V2 designs (30 from 2026-12-14, four poster covers from 2026-12-18), their roles and data needs.

Owner decisions (2026-12-14): all 30 designs from the canvas review join the system;
topic-specific designs run only on data from a person-written design spec (never model
guesses); the library goes live in autopilot only after the owner approves a dry run.

``missing(design_id, post)`` lists what a post lacks for a design; an empty list means the
design may be offered. Builders assume their requirements hold.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from src.design_library_v2 import covers, covers_poster, slides
from src.design_library_v2.model import PostData

COVER, INNER = "cover", "inner"
POST, WORK = "post", "work"  # a post-level slide shows the whole set; a work slide shows one work
OWNER_DECISION_DATE = "2026-12-14"
EAST_ASIAN_PRINT = re.compile(r"japan|japanese|ukiyo|woodblock print", re.I)


@dataclass(frozen=True)
class DesignSpec:
    id: str
    name: str
    role: str
    level: str
    builder: Callable
    check: Callable[[PostData], list[str]]
    spec_data: tuple[str, ...] = ()  # design-spec keys this design reads
    experiment: bool = True  # offered to the running cover experiment (src/cover_experiment.py)

    @property
    def needs_spec(self) -> bool:
        return bool(self.spec_data)


# --------------------------------------------------------------------------- checks
def _absent(p: PostData, *keys: str) -> list[str]:
    a = p.absent or {}
    return [f"absent.{k}" for k in keys if not a.get(k)]


def _named(p: PostData, key: str, *fields: str) -> list[str]:
    d = p.data.get(key)
    if not isinstance(d, dict):
        return [f"spec.{key}"]
    out = [f"spec.{key}.{f}" for f in fields if not d.get(f)]
    if "work" in fields and d.get("work") and p.work(d["work"]) is None:
        out.append(f"spec.{key}.work not in post")
    return out


def chk_redacted(p):
    out = _absent(p, "redact", "note")
    if not out and not re.search(rf"\b{re.escape(str(p.absent['redact']))}\b", p.headline):
        out.append("absent.redact not in headline")
    return out


def chk_slider(p):
    out = _absent(p, "year")
    return out or ([] if covers._before_after(p) else ["no works on both sides of absent.year"])


def chk_contents(p):
    return [] if 2 <= len(p.works) <= 8 else ["needs 2 to 8 inner works"]


def chk_accession(p):
    f = p.cover.facts
    out = [] if f.accession else ["cover accession"]
    if sum(1 for v in (f.medium, p.cover.dims, f.credit_line) if v) < 2:
        out.append("cover needs two of medium, size, credit")
    return out


def chk_year_dots(p):
    if not p.life:
        return ["artist life years"]
    born, died = p.life
    out = [] if died - born <= 110 else ["life longer than 110 years"]
    if not p.cover.year or not born <= p.cover.year <= died:
        out.append("cover year outside life")
    if p.distinct_years() < 3:
        out.append("works fall in fewer than 3 different years")
    return out


def chk_none(p):
    return []


def chk_footnotes(p):
    return [] if len(covers.footnote_plan(p)) >= 2 else ["fewer than two footnote anchors"]


def chk_strips(p):
    n = len(p.all_works)
    out = [] if 3 <= n <= 9 else ["needs 3 to 9 works"]
    if not p.data.get("statement") and p.distinct_years() < 2:
        out.append("all works share one year and the spec has no statement")
    return out


def chk_lookbook(p):
    return _named(p, "lookbook", "text")


def chk_broadsheet(p):
    return [] if len(p.paragraphs) >= 2 else ["caption needs two prose paragraphs"]


def chk_age(p):
    if not p.life or not p.cover.year:
        return ["artist life years and cover year"]
    age = p.cover.year - p.life[0]
    return [] if 10 <= age <= 110 else ["implausible age"]


def chk_empty_frame(p):
    return _absent(p, "title", "height_cm", "width_cm")


def chk_notebook(p):
    notes = p.data.get("notes")
    return [] if isinstance(notes, list) and 2 <= len(notes) <= 5 else ["spec.notes (2 to 5)"]


def chk_fan(p):
    text = " ".join([p.cover.culture, p.cover.facts.medium or "", p.cover.title])
    out = [] if (p.data.get("fan") or EAST_ASIAN_PRINT.search(text)) else ["not an East Asian print"]
    if not (p.cover.facts.medium or p.cover.dims):
        out.append("cover medium or size")
    return out


def chk_tabs(p):
    n = len(covers.tab_entries(p))
    out = ([] if 3 <= n <= 7 else ["needs 3 to 7 year tabs"]) + ([] if p.span() else ["no dated works"])
    # A tab is a plain year: "c. 1597", "after 1620" or "1610s" would be shown as exact or left out.
    if any(not re.fullmatch(r"\d{4}", w.date_text.strip()) for w in p.all_works):
        out.append("a work without an exact year")
    return out


def chk_ruler(p):
    f = p.cover.facts
    return [] if f.height_cm and f.width_cm else ["cover size in cm"]


def chk_table(p):
    w = p.cover
    out = [] if w.artist and w.short_date else ["cover artist and date"]
    if not (w.facts.medium or w.dims):
        out.append("cover medium or size")
    return out


def chk_age_bars(p):
    return ([] if p.life else ["artist life years"]) + ([] if p.distinct_years() >= 3 else ["needs works from 3 different years"])


def chk_route(p):
    out = _named(p, "route", "title", "stops")
    stops = (p.data.get("route") or {}).get("stops") or []
    if not 2 <= len(stops) <= 3:
        out.append("route needs 2 to 3 stops")
    out += [f"route stop {s.get('work')} not in post" for s in stops if p.work(s.get("work")) is None]
    return out


def chk_stamps(p):
    out = _named(p, "stamps", "title", "items")
    items = (p.data.get("stamps") or {}).get("items") or []
    if not 2 <= len(items) <= 3:
        out.append("stamps need 2 to 3 items")
    out += [f"stamp {s.get('work')} not in post" for s in items if p.work(s.get("work")) is None]
    return out


def chk_departures(p):
    rows = slides.board_rows(p)
    out = [] if 3 <= len(rows) <= 9 else ["needs 3 to 9 dated rows"]
    out += [f"board label too long: {n}" for _, n, _ in rows if len(n) > 14]
    return out


def chk_playbill(p):
    return _named(p, "playbill", "work", "title", "story")


def chk_specimen(p):
    return _named(p, "specimen", "work", "focus", "name")


def chk_find(p):
    return _named(p, "find", "work", "question")


def chk_spotlight(p):
    return _named(p, "spotlight", "work", "point", "text")


def chk_panels(p):
    out = _named(p, "panels", "work", "items")
    if len((p.data.get("panels") or {}).get("items") or []) != 3:
        out.append("panels need 3 items")
    return out


def chk_glossary(p):
    return _named(p, "glossary", "work", "term", "definition")


def chk_turn(p):
    return [] if slides.turn_work(p) else ["no inner work wider than 1.3:1"]


def chk_pins(p):
    out = _named(p, "pins", "work", "points")
    if not 2 <= len((p.data.get("pins") or {}).get("points") or []) <= 6:
        out.append("pins need 2 to 6 points")
    return out


def chk_compare(p):
    out = _named(p, "compare", "a", "b", "title", "number")
    cd = p.data.get("compare") or {}
    out += [f"compare.{k} not in post" for k in ("a", "b") if cd.get(k) and p.work(cd[k]) is None]
    return out


def chk_overlay(p):
    out = _absent(p, "height_cm", "width_cm")
    w = slides.overlay_work(p)
    if w is None:
        out.append("spec.overlay.work")
    elif not (w.facts.height_cm and w.facts.width_cm):
        out.append("overlay work size")
    return out


def chk_colophon(p):
    return [] if len(p.works) >= 1 else ["needs inner works"]


_SPECS = (
    DesignSpec("V01", "Redacted headline", COVER, POST, covers.c01_redacted, chk_redacted, ("absent",)),
    DesignSpec("V02", "Before and after slider", COVER, POST, covers.c02_slider, chk_slider, ("absent",)),
    # Out of the cover experiment (owner decision 2026-12-19): the work is small, half the page is
    # empty and the list says little when the works are numbered plates.
    DesignSpec("V03", "Contents page", COVER, POST, covers.c03_contents, chk_contents, experiment=False),
    DesignSpec("V04", "Accession number", COVER, WORK, covers.c04_accession, chk_accession),
    DesignSpec("V05", "A dot for every year", COVER, POST, covers.c05_year_dots, chk_year_dots),
    DesignSpec("V06", "Tissue guard", COVER, WORK, covers.c06_tissue, chk_none),
    DesignSpec("V07", "Footnoted headline", COVER, WORK, covers.c07_footnotes, chk_footnotes),
    DesignSpec("V08", "Strips of the set", COVER, POST, covers.c08_strips, chk_strips),
    DesignSpec("V09", "Lookbook crop", COVER, WORK, covers.c09_lookbook, chk_lookbook, ("lookbook",)),
    DesignSpec("V10", "Broadsheet", COVER, POST, covers.c10_broadsheet, chk_broadsheet),
    DesignSpec("V11", "Age numeral", COVER, WORK, covers.c11_age, chk_age),
    DesignSpec("V12", "The empty frame", COVER, POST, covers.c12_empty_frame, chk_empty_frame, ("absent",)),
    DesignSpec("V13", "Field notebook", COVER, WORK, covers.c13_notebook, chk_notebook, ("notes",)),
    DesignSpec("V14", "Fan print", COVER, WORK, covers.c14_fan, chk_fan),
    DesignSpec("V15", "Divider tabs", COVER, POST, covers.c15_tabs, chk_tabs),
    # Owner picks from the poster concept canvas (2026-12-18): dry run only, kept out of the
    # cover experiment until its first comparison is read.
    DesignSpec("V37", "Ruler", COVER, WORK, covers_poster.c37_ruler, chk_ruler, experiment=False),
    DesignSpec("V39", "Slice and table", COVER, WORK, covers_poster.c39_slice_table, chk_table, experiment=False),
    DesignSpec("V40", "Loupe", COVER, WORK, covers_poster.c40_loupe, chk_none, experiment=False),
    DesignSpec("V42", "Nine tiles", COVER, WORK, covers_poster.c42_nine_tiles, chk_none, experiment=False),
    DesignSpec("V16", "Age at each work", INNER, POST, slides.s16_age_bars, chk_age_bars),
    DesignSpec("V17", "The road", INNER, POST, slides.s17_route, chk_route, ("route",)),
    DesignSpec("V18", "Station stamps", INNER, POST, slides.s18_stamps, chk_stamps, ("stamps",)),
    DesignSpec("V19", "Departure board", INNER, POST, slides.s19_departures, chk_departures),
    DesignSpec("V20", "Playbill", INNER, WORK, slides.s20_playbill, chk_playbill, ("playbill",)),
    DesignSpec("V21", "Specimen label", INNER, WORK, slides.s21_specimen, chk_specimen, ("specimen",)),
    DesignSpec("V22", "Find the detail", INNER, WORK, slides.s22_find, chk_find, ("find",)),
    DesignSpec("V23", "Lights out", INNER, WORK, slides.s23_lights_out, chk_spotlight, ("spotlight",)),
    DesignSpec("V24", "Three panels", INNER, WORK, slides.s24_panels, chk_panels, ("panels",)),
    DesignSpec("V25", "Dictionary entry", INNER, WORK, slides.s25_dictionary, chk_glossary, ("glossary",)),
    DesignSpec("V26", "Turn your phone", INNER, WORK, slides.s26_turn, chk_turn),
    DesignSpec("V27", "Numbered pins", INNER, WORK, slides.s27_pins, chk_pins, ("pins",)),
    DesignSpec("V28", "Two works", INNER, POST, slides.s28_compare, chk_compare, ("compare",)),
    DesignSpec("V29", "Size overlay", INNER, POST, slides.s29_overlay, chk_overlay, ("absent", "overlay")),
    DesignSpec("V30", "Colophon", INNER, POST, slides.s30_colophon, chk_colophon),
)

DESIGNS: dict[str, DesignSpec] = {s.id: s for s in _SPECS}


def get_design(design_id: str) -> DesignSpec:
    try:
        return DESIGNS[design_id]
    except KeyError:
        raise KeyError(f"unknown V2 design: {design_id}") from None


def missing(design_id: str, post: PostData) -> list[str]:
    try:
        return get_design(design_id).check(post)
    except (KeyError, TypeError, ValueError) as error:  # malformed spec data
        return [f"bad data: {type(error).__name__}: {error}"]


def available(post: PostData, role: str | None = None) -> list[str]:
    return [d.id for d in _SPECS if (role is None or d.role == role) and not missing(d.id, post)]
