"""Cover copy checks (round 4, owner brief 2026-12-09).

Two deterministic checks over a Studio manifest, no model call:

* ``viewer_text_dash_violations``: zero em-dashes in every text the viewer sees (cover headline,
  subtitle, cover credit, plaques, caption). Museum titles are shown through K7 display
  normalization, so a dash in the raw record is not a violation; a dash that reaches the viewer is.
* ``check_cover_claims``: verifiable claims in the cover headline and subtitle (age, date,
  technique, number) are checked per work against the package's museum fields. A work that
  contradicts a claim is an error (blocks); a claim the records cannot settle is "unsure" (review).

Only museum-sourced fields count as evidence (medium, technique, classification, title,
description, research and evidence notes); generated inclusion reasons never do.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.artwork_metadata import display_artist_name, display_museum_text, display_title, states_bce

EM_DASH = "—"

# --- viewer text ---------------------------------------------------------------------------


def _works(manifest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    seen: set[str] = set()
    works: list[Mapping[str, Any]] = []
    for art in [manifest.get("cover_artwork"), *(manifest.get("artworks") or [])]:
        if not isinstance(art, Mapping):
            continue
        key = str(art.get("canonical_id") or art.get("id") or id(art))
        if key not in seen:
            seen.add(key)
            works.append(art)
    return works


def _copy(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    bundle = manifest.get("copy_bundle")
    return bundle if isinstance(bundle, Mapping) else {}


def viewer_texts(manifest: Mapping[str, Any]) -> list[dict[str, str]]:
    """Every viewer-facing string, in the form the slides and caption show it."""
    from src.cover_lab.creative_director import cover_credit_line

    texts: list[dict[str, str]] = []
    bundle = _copy(manifest)
    for field in ("cover_headline", "cover_subtitle"):
        if bundle.get(field):
            texts.append({"field": field, "text": str(bundle[field])})
    cover = manifest.get("cover_artwork")
    if isinstance(cover, Mapping):
        credit = cover_credit_line(str(cover.get("artist") or cover.get("artist_name") or ""),
                                   str(cover.get("year") or cover.get("date") or ""))
        texts.append({"field": "cover_credit", "text": credit})
    for index, art in enumerate(_works(manifest), start=1):
        texts.append({"field": f"plaque:{index}", "text": display_title(art.get("title"))})
    if manifest.get("caption"):
        texts.append({"field": "caption", "text": str(manifest["caption"])})
    return texts


def viewer_text_dash_violations(manifest: Mapping[str, Any]) -> list[dict[str, str]]:
    return [{"field": t["field"], "text": t["text"][:120]} for t in viewer_texts(manifest) if EM_DASH in t["text"]]


# --- dates ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class DateSpan:
    lo: int
    hi: int
    circa: bool = False


CIRCA_MARGIN = 2  # years an approximate date ("c. 1834") may be off either way
_CIRCA_RE = re.compile(r"\b(?:c\.|ca\.|circa|about|around)\s*", re.IGNORECASE)
_CENTURY_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)[\s-]+century\b", re.IGNORECASE)
_DECADE_RE = re.compile(r"\b(?:(early|mid|late)[\s-]+)?(1\d{2})0s\b", re.IGNORECASE)
_RANGE_RE = re.compile(r"\b(1\d{3})\s*(?:/|–|-|to)\s*(\d{2,4})\b")
_YEAR_RE = re.compile(r"\b(1\d{3}|20\d{2})\b")


def date_span(text: object) -> DateSpan | None:
    raw = " ".join(str(text or "").split())
    if not raw or states_bce(raw):  # no CE span: a claim about such a work goes to review
        return None
    circa = bool(_CIRCA_RE.search(raw))
    if m := _RANGE_RE.search(raw):
        lo, tail = int(m.group(1)), m.group(2)
        hi = int(m.group(1)[: 4 - len(tail)] + tail)
        return DateSpan(lo, max(lo, hi), circa)
    if m := _DECADE_RE.search(raw):
        start = int(m.group(2)) * 10
        part = (m.group(1) or "").lower()
        lo, hi = {"early": (start, start + 4), "mid": (start + 3, start + 7), "late": (start + 5, start + 9)}.get(
            part, (start, start + 9))
        return DateSpan(lo, hi, circa)
    if m := _YEAR_RE.search(raw):
        year = int(m.group(1))
        return DateSpan(year, year, circa)
    if m := _CENTURY_RE.search(raw):
        start = (int(m.group(1)) - 1) * 100
        return DateSpan(start, start + 99, circa)
    return None


def _widened(span: DateSpan) -> tuple[int, int]:
    margin = CIRCA_MARGIN if span.circa else 0
    return span.lo - margin, span.hi + margin


# --- evidence ------------------------------------------------------------------------------


def _evidence(art: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "medium", "classification", "artistic_technique_json", "description", "evidence_notes",
                "research_notes"):
        value = art.get(key)
        if isinstance(value, (Mapping, list, tuple)):
            value = json.dumps(value, ensure_ascii=False)
        if value:
            parts.append(str(value))
    return " ".join(parts)


def _surname(artist: str) -> str:
    words = [w for w in re.split(r"\s+", artist) if w[:1].isalpha()]
    return words[-1] if words else ""


def _birth_years(works: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Artist -> birth year from "(1760-1849)" or "(Japanese, 1760–1849)" next to the name."""
    births: dict[str, int] = {}
    corpus = " ".join(_evidence(a) for a in works)
    for art in works:
        artist = display_artist_name(art.get("artist") or art.get("artist_name") or "")
        if not artist or artist in births:
            continue
        explicit = art.get("artist_birth_year") or art.get("artist_begin_date")
        if str(explicit or "").strip().isdigit():
            births[artist] = int(explicit)
            continue
        name = re.escape(_surname(artist))
        if not name:
            continue
        m = re.search(name + r"[^()]{0,40}\((?:[^()]{0,40},\s*)?(1\d{3})\s*[-–]\s*1\d{3}\)", corpus)
        if m:
            births[artist] = int(m.group(1))
    return births


# --- claims --------------------------------------------------------------------------------

_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
         "ninety": 90}
_NUM = r"(\d{1,3}|(?:" + "|".join(_TENS) + r")(?:-(?:" + "|".join(list(_UNITS)[:9]) + r"))?|" + "|".join(_UNITS) + r")"
_DECADES_OF_LIFE = {"twenties": 20, "thirties": 30, "forties": 40, "fifties": 50, "sixties": 60, "seventies": 70,
                    "eighties": 80, "nineties": 90}


def _number(word: str) -> int:
    word = word.lower()
    if word.isdigit():
        return int(word)
    if "-" in word:
        tens, unit = word.split("-", 1)
        return _TENS[tens] + _UNITS[unit]
    return _TENS.get(word) or _UNITS[word]


# "Beyond Thirty-Six Views" counts things, not years: a plural noun after the number ends an age claim.
_NOT_COUNTED = r"\b(?!\s+(?!years\b)[a-z]+s\b)"
_AGE_MIN_RE = re.compile(r"\b(?:after|past|over|beyond)\s+(?:turning\s+|the\s+age\s+of\s+|age\s+)?" + _NUM
                         + _NOT_COUNTED + r"|\bturning\s+" + _NUM + _NOT_COUNTED, re.IGNORECASE)
_AGE_AT_RE = re.compile(r"\b(?:at|aged)\s+(?:the\s+age\s+of\s+)?" + _NUM + _NOT_COUNTED, re.IGNORECASE)
_AGE_DECADE_RE = re.compile(r"\bin\s+(?:his|her|their)\s+(" + "|".join(_DECADES_OF_LIFE) + r")\b", re.IGNORECASE)
_COUNT_RE = re.compile(r"\b" + _NUM + r"\s+([A-Za-z]+)", re.IGNORECASE)
COUNT_NOUNS = frozenset({"prints", "paintings", "panels", "works", "pictures", "images", "canvases", "artworks",
                         "drawings", "miniatures", "icons", "scrolls", "sheets"})

# Claim term -> evidence pattern. Medium terms also name what contradicts them.
SURFACE_TERMS: dict[str, str] = {
    "carved": r"carv|incis|engrav|sgraffito",
    "punched": r"punch|tool|stamp",
    "tooled": r"tool|punch|incis",
    "raised": r"raised|pastiglia|relief|embossed|moulded|molded",
    "incised": r"incis|engrav|sgraffito",
    "burnished": r"burnish",
    "gilded": r"gild|gilt|gold leaf",
    "gold": r"\bgold|gilt|gild",
    "silver": r"silver",
    "lacquer": r"lacquer",
}
MEDIUM_TERMS: dict[str, tuple[str, str]] = {
    "woodblock": (r"woodblock|woodcut|block print", r"\boil\b|tempera|fresco|watercolou?r on|gouache|bronze|marble"),
    "woodcut": (r"woodcut|woodblock", r"\boil\b|tempera|fresco|watercolou?r on|gouache|bronze|marble"),
    "etching": (r"etching|etched", r"\boil\b|tempera|fresco|gouache|bronze|marble"),
    "engraving": (r"engrav", r"\boil\b|tempera|fresco|gouache|marble"),
    "lithograph": (r"lithograph", r"\boil\b|tempera|fresco|gouache|bronze|marble"),
    "fresco": (r"fresco", r"woodblock|woodcut|etching|lithograph|\bon (?:canvas|panel|paper)\b"),
    "tempera": (r"tempera", r"woodblock|woodcut|etching|lithograph|\boil on canvas\b"),
    "oil": (r"\boil\b", r"woodblock|woodcut|etching|lithograph|tempera and gold"),
    "watercolor": (r"watercolou?r", r"woodblock|woodcut|etching|\boil on\b|tempera"),
}
_TECH_WORD_RE = re.compile(r"\b(" + "|".join(sorted({*SURFACE_TERMS, *MEDIUM_TERMS, "watercolour"}, key=len,
                                                     reverse=True)) + r")s?\b", re.IGNORECASE)
_HEADLINE_YEAR_RE = re.compile(r"\b(?:(early|mid|late)[\s-]+)?(1\d{3})(s)?\b|\b(\d{1,2})(?:st|nd|rd|th)[\s-]+century\b",
                               re.IGNORECASE)


def _overall(statuses: Sequence[str]) -> str:
    if "error" in statuses:
        return "error"
    return "unsure" if "unsure" in statuses or not statuses else "ok"


def _age_claims(text: str) -> list[tuple[str, int, int]]:
    claims: list[tuple[str, int, int]] = []
    for m in _AGE_MIN_RE.finditer(text):
        n = _number(m.group(1) or m.group(2))
        claims.append((m.group(0), n, 200))
    for m in _AGE_AT_RE.finditer(text):
        n = _number(m.group(1))
        if 10 <= n <= 110:
            claims.append((m.group(0), n, n))
    for m in _AGE_DECADE_RE.finditer(text):
        n = _DECADES_OF_LIFE[m.group(1).lower()]
        claims.append((m.group(0), n, n + 9))
    return claims


def _check_age(phrase: str, lo_age: int, hi_age: int, works, births) -> dict[str, Any]:
    rows = []
    for art in works:
        artist = display_artist_name(art.get("artist") or art.get("artist_name") or "")
        span = date_span(art.get("year") or art.get("date") or art.get("creation_date"))
        birth = births.get(artist)
        row = {"canonical_id": art.get("canonical_id"), "date": art.get("year") or art.get("date")}
        if birth is None:
            rows.append({**row, "status": "unsure", "detail": "birth_year_unknown"})
            continue
        if span is None:
            rows.append({**row, "status": "unsure", "detail": "date_unknown"})
            continue
        lo, hi = _widened(span)
        # Birth month unknown: in year Y the artist was Y - birth - 1 or Y - birth years old.
        age_lo, age_hi = lo - birth - 1, hi - birth
        if lo_age <= age_lo and age_hi <= hi_age:
            status = "ok"
        elif age_hi < lo_age or age_lo > hi_age:
            status = "error"
        else:
            status = "unsure"
        rows.append({**row, "status": status, "detail": f"born {birth}; age {age_lo}-{age_hi}"})
    return {"kind": "age", "term": phrase, "status": _overall([r["status"] for r in rows]), "works": rows}


def _check_years(phrase: str, claim: DateSpan, works) -> dict[str, Any]:
    rows = []
    for art in works:
        span = date_span(art.get("year") or art.get("date") or art.get("creation_date"))
        row = {"canonical_id": art.get("canonical_id"), "date": art.get("year") or art.get("date")}
        if span is None:
            rows.append({**row, "status": "unsure", "detail": "date_unknown"})
            continue
        lo, hi = _widened(span)
        rows.append({**row, "status": "ok" if lo <= claim.hi and claim.lo <= hi else "unsure"})
    # No dated work falls in the claimed period: the claim is wrong. Some do: review the rest.
    dated = [r for r in rows if r.get("detail") != "date_unknown"]
    if dated and len(dated) == len(rows) and all(r["status"] != "ok" for r in dated):
        status = "error"
    else:
        status = _overall([r["status"] for r in rows])
    return {"kind": "date", "term": phrase, "status": status, "works": rows}


def _check_technique(term: str, works) -> dict[str, Any]:
    key = "watercolor" if term == "watercolour" else term
    rows = []
    for art in works:
        evidence = _evidence(art).lower()
        medium = " ".join(str(art.get(k) or "") for k in ("medium", "artistic_technique_json")).lower()
        if key in MEDIUM_TERMS:
            support, contra = MEDIUM_TERMS[key]
            if re.search(support, evidence):
                status = "ok"
            elif medium and re.search(contra, medium):
                status = "error"
            else:
                status = "unsure"
        else:
            status = "ok" if re.search(SURFACE_TERMS[key], evidence) else "unsure"
        rows.append({"canonical_id": art.get("canonical_id"), "status": status})
    statuses = [r["status"] for r in rows]
    if key in MEDIUM_TERMS:
        status = _overall(statuses)
    else:
        # Records that do not mention a surface treatment do not disprove it.
        status = "ok" if statuses and all(s == "ok" for s in statuses) else "unsure"
    return {"kind": "technique", "term": key, "status": status, "works": rows}


def check_cover_claims(manifest: Mapping[str, Any]) -> dict[str, Any]:
    bundle = _copy(manifest)
    text = " ".join(str(bundle.get(f) or "") for f in ("cover_headline", "cover_subtitle")).strip()
    works = _works(manifest)
    claims: list[dict[str, Any]] = []
    if text and works:
        births = _birth_years(works)
        for phrase, lo_age, hi_age in _age_claims(text):
            claims.append(_check_age(phrase, lo_age, hi_age, works, births))
        if not any(c["kind"] == "age" for c in claims):
            for m in _HEADLINE_YEAR_RE.finditer(text):
                span = date_span(m.group(0))
                if span is not None:
                    claims.append(_check_years(m.group(0), span, works))
        for term in dict.fromkeys(m.group(1).lower() for m in _TECH_WORD_RE.finditer(text)):
            claims.append(_check_technique(term, works))
        titles = " ".join(display_museum_text(a.get("title")).lower() for a in works)
        for m in _COUNT_RE.finditer(text):
            noun = m.group(2).lower()
            if f"{m.group(1).lower()} {noun}" in titles or noun not in COUNT_NOUNS:
                continue  # a series title ("Thirty-Six Views") or a subject count, not the carousel
            n = _number(m.group(1))
            claims.append({"kind": "number", "term": m.group(0), "status": "ok" if n == len(works) else "error",
                           "works": [{"count": len(works)}]})
    errors = [c for c in claims if c["status"] == "error"]
    unsure = [c for c in claims if c["status"] == "unsure"]
    return {
        "text": text,
        "claims": claims,
        "errors": errors,
        "needs_review": bool(unsure),
        "review_reasons": [f"cover_claim_unsure:{c['kind']}:{c['term']}" for c in unsure],
    }
