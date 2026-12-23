"""Deterministic caption fact check (offline, no model calls).

Compares the English publish caption and the Turkish control caption of one package
against the package's own artwork metadata and sourced research facts:

* every year, decade, century and date range (digits, spelled-out English years,
  English and Turkish ordinals, Roman numerals),
* credit lines (artist, title, date, medium, museum),
* attribution qualifiers ("Attributed to", "Workshop of", "Copy after", "(?)" ...),
* leaks of system notes, QA warnings, raw research text, template placeholders and
  internal identifiers,
* claims with a date, number or proper name that no source supports.

Two severities:

* ``error``      a definite factual or editorial fault; the publish gate turns it into
                 ``editorial_blocked``.
* ``unverified`` no source supports the claim; never blocks, shown to the reviewer.

This is a set of conservative rules, not an art-history fact checker. A claim that
matches a source is not proven true, and a true claim that no source in the package
mentions is reported as unverified.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from src.artwork_metadata import display_artist_name, display_medium, display_title

ERROR = "error"
UNVERIFIED = "unverified"

# A date tied to a work by its title may differ this much when the metadata date is
# approximate ("c. 1560"); exact dates get no tolerance.
APPROX_TOLERANCE_YEARS = 10
# Consecutive words copied verbatim from a source note that count as pasted research.
VERBATIM_WORDS = 22


# ------------------------------------------------------------------ normalization
# Letters that NFKD does not decompose into a base letter plus a mark.
_TRANSLITERATE = str.maketrans({"ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ß": "ss",
                                "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "þ": "th", "ð": "d"})


def fold(text: object) -> str:
    """Accent-, case- and Turkish-dotless-i-insensitive form for comparisons."""
    value = str(text or "").replace("İ", "i").replace("ı", "i").translate(_TRANSLITERATE)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("’", "'").replace("‘", "'").replace("–", "-").replace("‑", "-")
    return " ".join(value.casefold().split())


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(text))


# ------------------------------------------------------------------ number words
_EN_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_EN_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_EN_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
    "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20, "twenty-first": 21,
}
_TR_ORDINAL_UNITS = {
    "birinci": 1, "ikinci": 2, "ucuncu": 3, "dorduncu": 4, "besinci": 5, "altinci": 6,
    "yedinci": 7, "sekizinci": 8, "dokuzuncu": 9,
}
_TR_ORDINAL_TENS = {"onuncu": 10, "yirminci": 20}
_TR_TENS = {"on": 10, "yirmi": 20}
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}


def _roman_to_int(text: str) -> int | None:
    value = text.lower()
    if not value or any(ch not in _ROMAN for ch in value):
        return None
    total = 0
    for index, ch in enumerate(value):
        current = _ROMAN[ch]
        nxt = _ROMAN[value[index + 1]] if index + 1 < len(value) else 0
        total += -current if current < nxt else current
    return total if 1 <= total <= 21 else None


def _en_small_number(text: str) -> int | None:
    """'seventy-two' -> 72, 'twenty' -> 20, 'five' -> 5 (0..99)."""
    parts = re.split(r"[\s-]+", text.strip())
    if len(parts) == 1:
        return _EN_UNITS.get(parts[0], _EN_TENS.get(parts[0]))
    if len(parts) == 2 and parts[0] in _EN_TENS and parts[1] in _EN_UNITS and _EN_UNITS[parts[1]] < 10:
        return _EN_TENS[parts[0]] + _EN_UNITS[parts[1]]
    return None


# ------------------------------------------------------------------ date mentions
@dataclass(frozen=True)
class DateMention:
    kind: str  # "y" (year interval) or "c" (century)
    lo: int  # negative for BCE: 1479 BCE is -1479, the 15th century BCE is -15
    hi: int
    raw: str
    start: int
    end: int

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.kind, self.lo, self.hi)

    def label(self) -> str:
        era = " BCE" if self.lo < 0 else ""
        first, last = (abs(self.hi), abs(self.lo)) if era and self.kind == "c" else (abs(self.lo), abs(self.hi))
        if self.kind == "c":
            return f"century {first}{era}"
        return f"{first}{era}" if first == last else f"{first}-{last}{era}"

    def year_interval(self) -> tuple[int, int]:
        if self.kind == "c" and self.lo < 0:
            return (self.lo * 100, (self.lo + 1) * 100)
        if self.kind == "c":
            # Accept both conventions: 1600 is the last year of the 16th century and,
            # colloquially, the first of the 17th ("the 1600s").
            return ((self.lo - 1) * 100, self.lo * 100)
        return (self.lo, self.hi)


_TEENS = "eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
_TENS_WORDS = "|".join(_EN_TENS)
_UNIT_WORDS = "one|two|three|four|five|six|seven|eight|nine"
_EN_SPELLED_YEAR_RE = re.compile(
    rf"\b({_TEENS})[\s-]+(hundred|(?:{_TENS_WORDS})(?:[\s-]+(?:{_UNIT_WORDS}))?|ten|{_TEENS}|oh[\s-]+(?:{_UNIT_WORDS}))\b",
    re.IGNORECASE,
)
_RANGE_RE = re.compile(r"(?<!\d[.,])(?<!\d)(1\d{3}|20\d{2})\s*(?:-|–|/|to|ila|ile)\s*(\d{2,4})(?![\d'’])")
_DECADE_EN_RE = re.compile(r"(?<!\d[.,])(?<!\d)(1\d{3}|20\d{2})['’]?s\b")
_DECADE_TR_RE = re.compile(r"(?<!\d[.,])(?<!\d)(1\d{3}|20\d{2})['’]?\s*(?:l[ae]r|l[ıiuü])", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d[.,])(?<![\d#])(1\d{3}|20\d{2})(?![\d.,]?\d)")
_EN_ORD_TOKEN = (
    r"(?:\d{1,2}(?:st|nd|rd|th)|twenty[\s-]first|" + "|".join(sorted(_EN_ORDINALS, key=len, reverse=True)) + r"|[IVXL]{1,5})"
)
_EN_CENTURY_RE = re.compile(
    rf"\b({_EN_ORD_TOKEN})(?:[\s-]+(?:and|or|to|through|into|,|early|mid|late|the)?[\s,-]*(?:early|mid|late)?[\s-]*({_EN_ORD_TOKEN}))?[\s-]+centur(?:y|ies)\b",
    re.IGNORECASE,
)
_TR_ORD_WORDS = (
    r"(?:(?:on|yirmi)\s+)?(?:birinci|ikinci|üçüncü|ucuncu|dördüncü|dorduncu|beşinci|besinci|altıncı|altinci|"
    r"yedinci|sekizinci|dokuzuncu)|onuncu|yirminci"
)
_TR_ORD_TOKEN = rf"(?:\d{{1,2}}\s*(?:\.|['’]?\s*(?:inci|ıncı|uncu|üncü|nci|ncı|ncu|ncü))|[IVXL]{{1,5}}\.|{_TR_ORD_WORDS})"
_TR_CENTURY_RE = re.compile(
    rf"({_TR_ORD_TOKEN})(?:\s*(?:ve|ile|veya|ila|-|–|,)\s*({_TR_ORD_TOKEN}))?\s*(?:yüzyıl|yuzyil|yy\b|asır|asir)",
    re.IGNORECASE,
)


def _en_ordinal_value(token: str) -> int | None:
    value = fold(token).replace(" ", "-")
    digits = re.match(r"^(\d{1,2})(?:st|nd|rd|th)$", value)
    if digits:
        return int(digits.group(1))
    if value in _EN_ORDINALS:
        return _EN_ORDINALS[value]
    return _roman_to_int(token) if token.isupper() else None


def _tr_ordinal_value(token: str) -> int | None:
    raw = token.strip()
    digits = re.match(r"^(\d{1,2})", raw)
    if digits:
        return int(digits.group(1))
    roman = re.match(r"^([IVXL]{1,5})\.$", raw)
    if roman:
        return _roman_to_int(roman.group(1))
    words = fold(raw).split()
    if len(words) == 1:
        word = words[0]
        return _TR_ORDINAL_UNITS.get(word, _TR_ORDINAL_TENS.get(word))
    if len(words) == 2 and words[0] in _TR_TENS and words[1] in _TR_ORDINAL_UNITS:
        return _TR_TENS[words[0]] + _TR_ORDINAL_UNITS[words[1]]
    return None


def _expand_range(first: str, second: str) -> tuple[int, int] | None:
    lo = int(first)
    if len(second) == 4:
        hi = int(second)
    elif len(second) == 2:
        hi = int(first[:2] + second)
    elif len(second) == 3:
        hi = int(first[0] + second)
    else:
        return None
    if hi < lo or hi - lo > 150:
        return None
    return lo, hi


# The era behind a date, also across a range: "1479 BCE", "1479\u20131425 BCE", "between 1479 and 1425 B.C.".
_BCE_AFTER_RE = re.compile(
    r"\s*(?:(?:-|\u2013|/|to|and|or)\s*(?:c\.\s*)?\d\w*(?:[\s-]+century)?\s*)?(?:BCE?\b|B\.\s?C\.)", re.IGNORECASE)
_TR_BCE_BEFORE_RE = re.compile(
    r"(?:\b[M\u0130i]\.?\s?\u00d6\.?|\bmilattan \u00f6nce)\s*(?:\d[\d.]*\s*(?:-|\u2013|/|ve|ile|ila)\s*)?$", re.IGNORECASE)


def _in_era(mention: DateMention, source: str, lang: str) -> DateMention:
    if lang == "tr":
        bce = _TR_BCE_BEFORE_RE.search(source[:mention.start])
    else:
        bce = _BCE_AFTER_RE.match(source, mention.end)
    return replace(mention, lo=-mention.hi, hi=-mention.lo) if bce else mention


def _centuries_of(year: int) -> set[int]:
    """Both conventions for a century's last year; negative centuries for BCE years."""
    size = abs(year)
    return {(1 if year > 0 else -1) * n for n in ((size - 1) // 100 + 1, size // 100 + 1)}


def extract_date_mentions(text: str, lang: str = "en") -> list[DateMention]:
    """Years, decades, ranges and centuries in ``text`` ("en" or "tr"), in reading order."""
    source = str(text or "")
    found: list[DateMention] = []
    taken: list[tuple[int, int]] = []

    def free(start: int, end: int) -> bool:
        return all(end <= a or start >= b for a, b in taken)

    def add(kind: str, lo: int, hi: int, match_start: int, match_end: int) -> None:
        found.append(DateMention(kind, lo, hi, source[match_start:match_end], match_start, match_end))
        taken.append((match_start, match_end))

    century_re = _TR_CENTURY_RE if lang == "tr" else _EN_CENTURY_RE
    ordinal = _tr_ordinal_value if lang == "tr" else _en_ordinal_value
    for match in century_re.finditer(source):
        values = [ordinal(match.group(1))]
        if match.group(2):
            values.append(ordinal(match.group(2)))
        values = [v for v in values if v is not None and 1 <= v <= 21]
        if not values:
            continue
        taken.append((match.start(), match.end()))
        for value in values:
            found.append(DateMention("c", value, value, match.group(0), match.start(), match.end()))

    for match in _RANGE_RE.finditer(source):
        if not free(match.start(), match.end()):
            continue
        expanded = _expand_range(match.group(1), match.group(2))
        if expanded:
            add("y", expanded[0], expanded[1], match.start(), match.end())

    decade_re = _DECADE_TR_RE if lang == "tr" else _DECADE_EN_RE
    for match in decade_re.finditer(source):
        if not free(match.start(), match.end()):
            continue
        year = int(match.group(1))
        span = 99 if year % 100 == 0 else 9
        add("y", year, year + span, match.start(), match.end())

    for match in _YEAR_RE.finditer(source):
        if free(match.start(), match.end()):
            year = int(match.group(1))
            add("y", year, year, match.start(), match.end())

    if lang != "tr":
        for match in _EN_SPELLED_YEAR_RE.finditer(source):
            if not free(match.start(), match.end()):
                continue
            high = _EN_UNITS[match.group(1).lower()]
            tail = match.group(2).lower()
            if tail == "hundred":
                low = 0
            elif tail.startswith("oh"):
                low = _EN_UNITS.get(re.split(r"[\s-]+", tail)[-1], -1)
            else:
                low = _en_small_number(tail) if _en_small_number(tail) is not None else -1
            if 0 <= low <= 99 and 10 <= high <= 20:
                year = high * 100 + low
                add("y", year, year, match.start(), match.end())

    found.sort(key=lambda m: (m.start, m.kind))
    return [_in_era(m, source, lang) for m in found]


# ------------------------------------------------------------------ findings
@dataclass(frozen=True)
class FactFinding:
    code: str
    severity: str
    lang: str
    detail: str
    excerpt: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "lang": self.lang,
            "detail": self.detail,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True)
class CaptionFactReport:
    errors: tuple[FactFinding, ...] = ()
    unverified: tuple[FactFinding, ...] = ()
    checked: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": [f.to_dict() for f in self.errors],
            "unverified": [f.to_dict() for f in self.unverified],
            "checked": dict(self.checked),
        }


# ------------------------------------------------------------------ package model
@dataclass
class _Work:
    cid: str
    title: str
    short_title: str
    artist_raw: str
    artist_display: str
    surnames: tuple[str, ...]
    qualifier: str
    date_text: str
    interval: tuple[int, int] | None
    approximate: bool
    medium: str
    museum: str
    source_text: str
    source_years: set[int]
    note_text: str = ""
    # "Monogrammist JDC(?)": the museum's uncertainty mark. Owner decision K1 (2026-12-09,
    # overrides Phase 10): credits keep it verbatim, prose states the doubt in words; a
    # dropped mark is a hard error.
    uncertain_mark: bool = False


_QUALIFIER_RE = re.compile(
    r"(?:\b(?:attributed\s+to|workshop\s+of|studio\s+of|copy\s+after|circle\s+of|followers?\s+of|"
    r"school\s+of|manner\s+of|imitator\s+of|style\s+of|possibly|probably|toegeschreven\s+aan|"
    r"atelier\s+van|navolger\s+van|kopie\s+naar|omgeving\s+van|vaerksted|værksted|werkstatt|umkreis|"
    r"nachfolger|zugeschrieben)\b|^\s*(?:after|naar|nach)\s+\S|[;(,]\s*(?:workshop|studio|atelier|værksted|"
    r"vaerksted)\b|\(\s*\?\s*\)|\?\s*$)",
    re.IGNORECASE,
)
# Words that keep an attribution visible in prose or credits.
_EN_HEDGE_RE = re.compile(
    r"\b(?:attributed|attribution|workshop|studio|atelier|circle|followers?|school|manner|imitator|copy|"
    r"copied|possibly|probably|perhaps|believed|thought\s+to|ascribed|assistants?|uncertain|style\s+of)\b|\?",
    re.IGNORECASE,
)
_TR_HEDGE_RE = re.compile(
    r"(?:atfedil|atfen|atolye|çevresi|cevresi|takipçi|takipci|ekol|okulu|kopya|muhtemelen|belki|olası|"
    r"olasi|olasılıkla|tarzında|tarzinda|üslubunda|uslubunda|yardımcı|yardimci|belirsiz|\?)",
    re.IGNORECASE,
)
_NAME_PARTICLES = {
    "van", "von", "de", "der", "den", "del", "della", "di", "da", "du", "la", "le", "ten", "ter", "y",
    "the", "elder", "younger", "ii", "iii", "jr", "sr", "and", "of", "after", "to", "attributed",
    "workshop", "studio", "circle", "follower", "followers", "school", "manner", "copy", "possibly",
    "probably", "unknown", "anonymous", "artist", "master", "monogrammist",
}
_GENERIC_SINGLE_TITLES = {
    "landscape", "portrait", "untitled", "still life", "study", "sketch", "figure", "head", "interior",
    "seascape", "drawing", "composition", "nude", "flowers", "view", "scene", "fragment",
}


def _first_text(*values: object) -> str:
    for value in values:
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            text = ", ".join(str(v) for v in value if v)
        else:
            text = str(value)
        if text.strip():
            return " ".join(text.split())
    return ""


def _json_list_text(value: object) -> str:
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        if isinstance(parsed, list):
            return ", ".join(str(v) for v in parsed if v)
    return _first_text(value)


def _date_interval(text: str) -> tuple[tuple[int, int] | None, bool]:
    mentions = extract_date_mentions(text, "en")
    if not mentions:
        return None, False
    lo = min(m.year_interval()[0] if m.kind == "c" else m.lo for m in mentions)
    hi = max(m.year_interval()[1] if m.kind == "c" else m.hi for m in mentions)
    approximate = bool(
        re.search(r"(?<![a-z])(?:c\.|ca\.?|circa|about|around|probably|possibly|before|after|\?)", text, re.I)
        or any(m.kind == "c" for m in mentions)
    )
    return (lo, hi), approximate


def _surnames(display: str) -> tuple[str, ...]:
    core = re.sub(r"\(.*?\)", " ", display)
    core = core.split(";")[0]
    words = [w for w in re.findall(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", core) if fold(w) not in _NAME_PARTICLES]
    if not words:
        return ()
    if len(words) == 1:
        return (fold(words[0]),) if len(words[0]) >= 3 else ()
    surname = fold(words[-1])
    # "Rembrandt van Rijn" is known as Rembrandt: keep the first name as an alias when
    # the name has particles in it, since museums and writers use both.
    aliases = [surname]
    if re.search(r"\b(?:van|von|de|da|di|del|della)\b", core, re.I) and len(words[0]) >= 4:
        aliases.append(fold(words[0]))
    return tuple(a for a in aliases if len(a) >= 3)


def _short_title(title: str) -> str:
    base = re.split(r"[:(]| - |,", title, maxsplit=1)[0].strip()
    return base.rstrip("….").strip()


def _research_texts(context: Mapping[str, Any] | None) -> dict[str, list[str]]:
    texts: dict[str, list[str]] = {}
    if not isinstance(context, Mapping):
        return texts
    for item in context.get("works") or ():
        if not isinstance(item, Mapping):
            continue
        cid = str(item.get("canonical_id") or "")
        bucket = texts.setdefault(cid, [])
        for note in item.get("curator_notes") or ():
            if isinstance(note, Mapping) and note.get("text"):
                bucket.append(str(note["text"]))
        secondary = item.get("secondary_description")
        if isinstance(secondary, Mapping) and secondary.get("text"):
            bucket.append(str(secondary["text"]))
        for key in ("iconography", "subject_terms", "style_terms"):
            for term in item.get(key) or ():
                if isinstance(term, Mapping) and term.get("term"):
                    bucket.append(str(term["term"]))
        for key in ("movement_or_period", "medium", "date", "title", "artist", "museum"):
            if item.get(key):
                bucket.append(str(item[key]))
    return texts


_SOURCE_FIELDS = (
    "title", "artist", "artist_name", "artist_display_name", "date", "year", "creation_date",
    "creation_date_display", "medium", "technique", "artistic_technique_json", "museum", "museum_name",
    "culture", "cultural_origin", "origin_place", "place", "classification", "movement", "movement_style",
    "style", "style_or_period", "description", "curator_note", "subjects", "subjects_json",
    "depicted_terms", "iconography", "department", "credit_line", "dimensions",
)


def _build_work(art: Mapping[str, Any], research: Mapping[str, list[str]]) -> _Work:
    cid = _first_text(art.get("canonical_id"), art.get("id"), art.get("artwork_id"))
    title = _first_text(art.get("title"))
    raw_candidates = [
        _first_text(art.get(key))
        for key in ("artist", "artist_name", "artist_display_name", "artist_display_original", "attribution")
    ]
    artist_raw = next((c for c in raw_candidates if c), "")
    qualifier = ""
    uncertain_mark = False
    for candidate in [*raw_candidates, _first_text(art.get("attribution_qualifier"))]:
        for match in _QUALIFIER_RE.finditer(candidate or ""):
            if "?" in match.group(0):
                uncertain_mark = True
                continue
            qualifier = qualifier or re.sub(r"\s+\S$", "", match.group(0)).strip(" ;,(")
    artist_display = display_artist_name(artist_raw)
    date_text = _first_text(art.get("year"), art.get("date"), art.get("creation_date"), art.get("creation_date_display"))
    interval, approximate = _date_interval(date_text)
    medium = display_medium(_first_text(_json_list_text(art.get("medium")), _json_list_text(art.get("technique")),
                                        _json_list_text(art.get("artistic_technique_json"))))
    museum = _first_text(art.get("museum"), art.get("museum_name"), art.get("source"))
    parts = [_json_list_text(art.get(key)) for key in _SOURCE_FIELDS]
    parts.extend(research.get(cid, ()))
    source_text = " \n ".join(p for p in parts if p)
    notes = [_first_text(art.get("description")), _first_text(art.get("curator_note")), *research.get(cid, ())]
    note_text = " \n ".join(n for n in notes if n and len(n.split()) >= VERBATIM_WORDS)
    # Only the stated years count: a range in a note ("Pater (1597–1678)", an NGA period
    # bin "1651 to 1700") grounds its two end years, not every year in between.
    source_years: set[int] = set()
    for mention in extract_date_mentions(source_text, "en"):
        if mention.kind == "y":
            source_years.update({mention.lo, mention.hi})
    return _Work(
        cid=cid,
        title=display_title(title) or title,
        short_title=_short_title(display_title(title) or title),
        artist_raw=artist_raw,
        artist_display=artist_display,
        surnames=_surnames(artist_display),
        qualifier=qualifier,
        date_text=date_text,
        interval=interval,
        approximate=approximate,
        medium=medium,
        museum=museum,
        source_text=source_text,
        source_years=source_years,
        note_text=note_text,
        uncertain_mark=uncertain_mark,
    )


def _package_artworks(package: Mapping[str, Any]) -> tuple[list[Mapping[str, Any]], Mapping[str, Any] | None]:
    artworks = package.get("artworks")
    cover = package.get("cover_artwork")
    if isinstance(artworks, list) and artworks:
        return [a for a in artworks if isinstance(a, Mapping)], cover if isinstance(cover, Mapping) else None
    works = package.get("works")
    if isinstance(works, list):
        inner = [w for w in works if isinstance(w, Mapping) and w.get("slot") != "cover"]
        covers = [w for w in works if isinstance(w, Mapping) and w.get("slot") == "cover"]
        return inner, covers[0] if covers else None
    return [], cover if isinstance(cover, Mapping) else None


@dataclass
class _Package:
    works: list[_Work]
    cover: _Work | None
    topic_text: str

    @property
    def all_works(self) -> list[_Work]:
        return [*self.works, *([self.cover] if self.cover else [])]

    def source_corpus(self) -> str:
        return " \n ".join([*(w.source_text for w in self.all_works), self.topic_text])


# ------------------------------------------------------------------ caption sections
_CREDIT_LINE_RE = re.compile(r"^\s*(\d{1,2})\.\s+(.+)$")
_COVER_LINE_RE = re.compile(r"^\s*(?:Cover|Kapak|Cover artwork|Kapak eseri)\s*:\s*(.+)$", re.IGNORECASE)


@dataclass
class _Sections:
    prose: list[str]
    credits: list[tuple[int | None, str]]  # (index or None for cover, text)


def _split_caption(caption: str) -> _Sections:
    prose: list[str] = []
    credits: list[tuple[int | None, str]] = []
    for raw_line in str(caption or "").splitlines():
        line = raw_line.strip()
        if not line:
            prose.append("")
            continue
        if fold(line).rstrip(":") in {"eser kunyeleri", "featured works", "credits", "kunyeler"}:
            continue
        if match := _COVER_LINE_RE.match(line):
            credits.append((None, match.group(1).strip()))
            continue
        if match := _CREDIT_LINE_RE.match(line):
            credits.append((int(match.group(1)), match.group(2).strip()))
            continue
        if line.startswith("#") and all(tok.startswith("#") for tok in line.split()):
            continue
        prose.append(line)
    paragraphs = [p.strip() for p in "\n".join(prose).split("\n\n") if p.strip()]
    return _Sections(prose=[" ".join(p.split()) for p in paragraphs], credits=credits)


_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'“‘(]?[A-ZÇĞİÖŞÜ0-9])")
_CLAUSE_RE = re.compile(
    r";|,\s+(?:while|whereas|and|but)\s+|\s+(?:while|whereas)\s+|,\s+(?:ise|oysa|ama|fakat)\s+|\s+iken\b|(?<=ken),\s+",
    re.I,
)


_ABBREVIATION_END_RE = re.compile(
    r"(?:\b(?:SS|St|Ste|Sta|Sto|Mr|Mrs|Ms|Dr|No|Nos|nr|inv|c|ca|cf|vol|fig|Jr|Sr|Mt|Ft|vs|Dircksdr|Jansdr)|"
    r"(?<![\w.])[A-Z])\.$"
)


def _sentences(paragraphs: Iterable[str]) -> list[str]:
    out: list[str] = []
    for paragraph in paragraphs:
        pieces = [p.strip() for p in _SENTENCE_RE.split(paragraph) if p.strip()]
        merged: list[str] = []
        for piece in pieces:
            # "SS. Giovanni", "J. C. Dahl", "c. 1560" end in a dot without ending a sentence.
            if merged and _ABBREVIATION_END_RE.search(merged[-1]):
                merged[-1] = f"{merged[-1]} {piece}"
            else:
                merged.append(piece)
        out.extend(merged)
    return out


# ------------------------------------------------------------------ work references in prose
def _title_refs(text: str, works: Sequence[_Work]) -> list[tuple[_Work, int, int]]:
    folded = fold(text)
    refs: list[tuple[_Work, int, int]] = []
    for work in works:
        # "Gentileschi's Lute Player" names "The Lute Player": prose often drops the article.
        bare = re.sub(r"^(?:the|a|an)\s+(?=\S+\s+\S)", "", work.short_title, flags=re.I)
        for candidate in dict.fromkeys((work.title, work.short_title, bare)):
            needle = fold(candidate).rstrip(".")
            if not needle:
                continue
            words = needle.split()
            if len(words) == 1 and (len(needle) < 8 or needle in _GENERIC_SINGLE_TITLES):
                continue
            if needle in _GENERIC_SINGLE_TITLES:
                continue
            for match in re.finditer(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", folded):
                if len(words) == 1:
                    # One-word titles must be written as a title (capitalised) in the prose.
                    original = text[match.start(): match.end()] if len(text) == len(folded) else ""
                    if original and not original[:1].isupper():
                        continue
                refs.append((work, match.start(), match.end()))
            if any(r[0] is work for r in refs):
                break
    return refs


def _artist_refs(text: str, works: Sequence[_Work]) -> list[tuple[_Work, int, int]]:
    folded = fold(text)
    refs: list[tuple[_Work, int, int]] = []
    for work in works:
        for surname in work.surnames:
            for match in re.finditer(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", folded):
                refs.append((work, match.start(), match.end()))
    return refs


def _date_fits_work(mention: DateMention, work: _Work) -> bool:
    lo, hi = mention.year_interval()
    if work.interval is not None:
        w_lo, w_hi = work.interval
        tol = APPROX_TOLERANCE_YEARS if work.approximate else 0
        if lo <= w_hi + tol and hi >= w_lo - tol:
            return True
    if any(lo <= year <= hi for year in work.source_years):
        return True
    return False


# ------------------------------------------------------------------ leak rules
_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("template_placeholder", re.compile(r"\{\{?\s*[A-Za-z_][\w.]*\s*\}?\}|\[(?:TODO|TBD|PLACEHOLDER|INSERT|NAME|DATE|TITLE)[^\]]*\]|\bTODO\b|\bTBD\b|lorem ipsum|\bXXX\b|<\s*/?\s*[a-z][a-z0-9]*[^>]*>", re.I)),
    ("null_value", re.compile(r"(?:^|[,(:]\s*)(?:None|null|undefined|NaN|nan)(?=\s*(?:[,)\n]|$))", re.M)),
    ("internal_id", re.compile(r"\bpkg-[0-9a-f]{6,}\b|(?<![#\w])[a-z]{2,16}_[A-Za-z]{0,6}[0-9][\w.-]*\b|\bQ\d{4,}\b|\bEXP-[A-Z]+-\d+\b")),
    ("snake_case_token", re.compile(r"(?<![#\w/.@])[a-z]+(?:_[a-z0-9]+)+\b")),
    ("citation_marker", re.compile(r"\[\d{1,3}\]")),
    ("catalogue_term", re.compile(r"\b[a-z]+(?: [a-z]+)? \((?:paint|visual works?|object genre|material|process|genre|people|style)\)|(?<![\w/])[a-z]{3,}/[a-z]{3,}(?![\w/])", re.I)),
)
_LEAK_PHRASES_EN: tuple[str, ...] = (
    "primary subject:", "secondary subject:", "in museum subject tags", "in title (", "matched keyword",
    "curatorial tier", "selection reason", "inclusion reason", "relation to topic", "qa warning", "qa note",
    "qa:", "quality gate", "preflight", "needs human review", "fallback copy", "deterministic template",
    "as an ai", "language model", "here is the caption", "here's the caption", "here is your caption",
    "here is the translation", "translation:", "note to editor", "editor's note", "internal note",
    "do not publish", "draft only", "review required", "uncertain:", "research notes", "curator notes:",
    "no quotable curator note", "source data", "warning:", "system note", "catalogue records tag",
    "catalogue record for", "among its subjects", "museum subject tags", "catalogue tags",
)
_LEAK_PHRASES_TR: tuple[str, ...] = (
    "birincil ozne", "ikincil ozne", "kuratoryel baglam notu", "eser adinda", "konu etiketlerinde",
    "secim gerekcesi", "dahil edilme gerekcesi", "kalite kontrol", "qa uyarisi", "sistem notu", "ic not",
    "editore not", "yapay zeka", "iste caption", "iste ceviri", "ceviri:", "uyari:", "yayinlama",
    "dogrulanamadi", "taslak metin",
)


def _leaks(text: str, lang: str) -> list[FactFinding]:
    findings: list[FactFinding] = []
    for code, pattern in _LEAK_PATTERNS:
        for match in pattern.finditer(text):
            token = match.group(0).strip()
            if code == "catalogue_term" and fold(token) in {"and/or", "his/her", "he/she"}:
                continue
            findings.append(FactFinding("leak", ERROR, lang, f"{code}: {token}", _excerpt(text, match.start())))
            break
    folded = fold(text)
    for phrase in (_LEAK_PHRASES_TR if lang == "tr" else ()) + _LEAK_PHRASES_EN:
        index = folded.find(fold(phrase))
        if index >= 0:
            # One system-note finding per text: the phrases usually travel together.
            findings.append(FactFinding("leak", ERROR, lang, f"system_note: {phrase}", _excerpt(folded, index)))
            break
    return findings


def _verbatim_leaks(prose: str, package: _Package, lang: str) -> list[FactFinding]:
    words = _tokens(prose)
    if len(words) < VERBATIM_WORDS:
        return []
    shingles = {" ".join(words[i : i + VERBATIM_WORDS]) for i in range(len(words) - VERBATIM_WORDS + 1)}
    titles = [" ".join(_tokens(w.title)) for w in package.all_works]
    for work in package.all_works:
        # Titles and credit fields are not research text; only long prose notes count.
        source = " ".join(_tokens(work.note_text))
        if len(source.split()) < VERBATIM_WORDS:
            continue
        for shingle in shingles:
            if any(shingle in title or title and title in shingle for title in titles):
                continue
            if shingle in source:
                return [FactFinding("leak", ERROR, lang, "raw_research_text: verbatim copy of a source note",
                                    shingle)]
    return []


def _excerpt(text: str, index: int, width: int = 90) -> str:
    start = max(0, index - 30)
    snippet = text[start : start + width]
    return ("…" if start else "") + snippet.strip() + ("…" if start + width < len(text) else "")


# ------------------------------------------------------------------ credit checks
def _hyphens(text: str) -> str:
    """'Blue and Gold - Southampton' and 'Blue and Gold-Southampton' compare equal."""
    return re.sub(r"\s*[-–]\s*", "-", str(text or ""))


def _match_credit_work(index: int | None, text: str, package: _Package) -> _Work | None:
    if index is None:
        return package.cover
    folded = fold(text)
    best: tuple[int, _Work] | None = None
    for position, work in enumerate(package.works, start=1):
        title = fold(_hyphens(work.title)).rstrip("…").strip()
        score = 0
        if title and (title in folded or (len(title) > 40 and title[:40] in folded)):
            score += 4
        artist = fold(_hyphens(work.artist_display))
        if artist and (artist in folded or any(s in folded for s in work.surnames)):
            score += 2
        if position == index:
            score += 1
        if score and (best is None or score > best[0]):
            best = (score, work)
    if best is not None and best[0] >= 2:
        return best[1]
    if 1 <= index <= len(package.works):
        return package.works[index - 1]
    return None


def _check_credit(index: int | None, text: str, package: _Package, lang: str) -> list[FactFinding]:
    text = _hyphens(text)
    work = _match_credit_work(index, text, package)
    if work is None:
        return [FactFinding("credit_unmatched", UNVERIFIED, lang, "credit line has no matching work", text[:120])]
    findings: list[FactFinding] = []
    folded = fold(text)
    title = fold(_hyphens(work.title)).rstrip("…").strip()
    title_ok = bool(title) and (title in folded or (len(title) > 40 and title[:40] in folded))
    remainder = folded.replace(title, " ") if title_ok else folded
    expected_artist = fold(_hyphens(work.artist_display))
    if expected_artist and expected_artist not in {"artist unknown", "unknown artist", "unknown", "anonymous"}:
        if expected_artist not in folded and not any(s in folded for s in work.surnames):
            findings.append(FactFinding("credit_artist_mismatch", ERROR, lang,
                                        f"expected artist '{work.artist_display}'", text[:140]))
    if work.qualifier and not _keeps_qualifier(text, work):
        findings.append(FactFinding("attribution_qualifier_dropped", ERROR, lang,
                                    f"metadata says '{work.qualifier}' for {work.artist_raw}", text[:140]))
    if work.uncertain_mark and "?" not in text:
        findings.append(FactFinding("attribution_uncertainty_dropped", ERROR, lang,
                                    f"metadata marks '{work.artist_raw}' with '(?)'; the credit must keep it",
                                    text[:140]))
    if work.interval is not None:
        mentions = extract_date_mentions(remainder, "en")
        expected = {m.key for m in extract_date_mentions(fold(work.date_text), "en")}
        stated = {m.key for m in mentions}
        wrong = [m for m in mentions if m.key not in expected and not _date_fits_work(m, work)]
        if wrong or (expected and not stated):
            detail = (f"credit says {', '.join(m.label() for m in wrong)}; " if wrong else "credit has no date; ")
            findings.append(FactFinding("credit_date_mismatch", ERROR, lang,
                                        detail + f"metadata date '{work.date_text}'", text[:140]))
    if not title_ok and title:
        findings.append(FactFinding("credit_title_mismatch", UNVERIFIED, lang,
                                    f"expected title '{work.title[:80]}'", text[:140]))
    museum = fold(_hyphens(work.museum))
    if museum and museum not in folded:
        findings.append(FactFinding("credit_museum_mismatch", UNVERIFIED, lang,
                                    f"expected museum '{work.museum}'", text[:140]))
    medium = fold(_hyphens(work.medium))
    if medium and medium not in folded and medium[:25] not in folded:
        findings.append(FactFinding("credit_medium_mismatch", UNVERIFIED, lang,
                                    f"expected medium '{work.medium[:60]}'", text[:140]))
    return findings


# ------------------------------------------------------------------ prose checks
_POSSESSIVE_EN = r"([A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]+){0,3})['’]s?\s+$"
_BY_EN = r"^\s*,?\s*by\s+([A-Z][\w'’.-]+(?:\s+(?:van|von|de|der|del|da|di|la|le|[A-Z][\w'’.-]+)){0,4})"
_POSSESSIVE_TR = r"([A-ZÇĞİÖŞÜ][\w.-]+(?:\s+[A-ZÇĞİÖŞÜ][\w.-]+){0,3})['’](?:n?[ıiuü]n|n?[ıiuü]n)\s+$"


def _adjacent_artist_names(sentence: str, start: int, end: int, lang: str) -> list[str]:
    before = sentence[max(0, start - 60) : start]
    after = sentence[end : end + 60]
    names: list[str] = []
    pattern = _POSSESSIVE_TR if lang == "tr" else _POSSESSIVE_EN
    if match := re.search(pattern, before):
        names.append(match.group(1))
    if lang != "tr" and (match := re.match(_BY_EN, after)):
        names.append(match.group(1))
    return names


def _names_artist(name: str, work: _Work) -> bool:
    name_tokens = {t for t in _tokens(name) if t not in _NAME_PARTICLES}
    return bool(name_tokens & (set(_tokens(work.artist_display)) | set(work.surnames)))


def _resolved_title_refs(sentence: str, works: Sequence[_Work], lang: str) -> list[tuple[_Work, int, int]]:
    """Title references, with a span shared by works of the same name resolved by its artist.

    "Gentileschi's Lute Player" matches both "The Lute Player" (Gentileschi) and "Lute
    Player" (Valentin); the possessive names the work, so only Gentileschi's is kept. A
    span no adjacent name resolves keeps every match, as before.
    """
    refs = _title_refs(sentence, works)
    resolved: list[tuple[_Work, int, int]] = []
    for work, start, end in refs:
        rivals = [w for w, s, e in refs if w is not work and s < end and start < e]
        if rivals:
            names = _adjacent_artist_names(sentence, start, end, lang)
            if names and not any(_names_artist(n, work) for n in names) and any(
                _names_artist(n, w) for n in names for w in rivals
            ):
                continue
        resolved.append((work, start, end))
    return resolved


# Short names writers give the holding institution in a possessive ("the Met's Calm Sea").
_INSTITUTION_SHORT_NAMES: tuple[tuple[str, ...], ...] = tuple(
    tuple(_tokens(name)) for name in (
        "Met", "Metropolitan", "NGA", "National Gallery", "Cleveland", "Orsay", "Louvre", "Rijksmuseum",
        "Rijks", "Art Institute", "AIC", "Getty", "Städel", "Prado", "Uffizi", "Mauritshuis", "Tate",
        "Hermitage", "Belvedere", "SMK", "Mia", "CMA", "MFA", "Smithsonian",
    )
)
# Capitalised words the possessive pattern can sweep up in front of a museum name.
_INSTITUTION_LEAD_WORDS = {"the", "in", "at", "from", "on", "of", "and", "for", "with", "this", "that"}


def _contains_run(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    size = len(needle)
    return any(tuple(haystack[i : i + size]) == tuple(needle) for i in range(len(haystack) - size + 1))


def _names_institution(name: str, package: _Package) -> bool:
    """True when a possessive names the holding museum, not a person ("Cleveland's Cliff at Étretat").

    The name's words must run inside a known short name or a package work's museum name. A
    name that is also the artist of a package work stays a person: "Monet's Water Lilies" for
    Manet's canvas at the Musée Marmottan Monet is still a wrong artist.
    """
    tokens = _tokens(name)
    while tokens and tokens[0] in _INSTITUTION_LEAD_WORDS:
        tokens = tokens[1:]
    if not tokens or any(_names_artist(name, work) for work in package.all_works):
        return False
    institutions = [*_INSTITUTION_SHORT_NAMES, *(_tokens(w.museum) for w in package.all_works if w.museum)]
    return any(_contains_run(institution, tokens) for institution in institutions)


def _named_artist_mismatch(sentence: str, package: _Package, lang: str) -> list[FactFinding]:
    findings: list[FactFinding] = []
    folded_sentence = fold(sentence)
    if len(folded_sentence) != len(sentence):
        return findings
    for work, start, end in _resolved_title_refs(sentence, package.all_works, lang):
        names = _adjacent_artist_names(sentence, start, end, lang)
        for name in names:
            name_tokens = {t for t in _tokens(name) if t not in _NAME_PARTICLES}
            if name_tokens and not _names_artist(name, work) and not _names_institution(name, package):
                findings.append(FactFinding("wrong_artist", ERROR, lang,
                                            f"'{work.title[:60]}' is by {work.artist_display}, prose names {name}",
                                            sentence[:160]))
    return findings


_APPROX_BEFORE_RE = re.compile(
    r"(?:around|about|circa|c\.|ca\.|roughly|nearly|approximately|yaklaşık|yaklasik|aşağı yukarı)\s*$", re.I
)
_APPROX_AFTER_RE = re.compile(r"^['’]?\w{0,4}\s*(?:civar|sular|dolay|gibi)", re.I)


def _approximate_context(sentence: str, mention: DateMention) -> bool:
    before = sentence[max(0, mention.start - 16) : mention.start]
    after = sentence[mention.end : mention.end + 16]
    return bool(_APPROX_BEFORE_RE.search(before) or _APPROX_AFTER_RE.search(after))


# Provenance and collection history: a date in such a clause is not the date of making.
_PROVENANCE_RE = re.compile(
    r"\b(?:hung|belonged|owned|in the (?:\w+\s+){0,3}collection|acquired|bought|sold|inherited|"
    r"was published as|published as|exhibited|bequeathed|looted|stolen|restituted)\b",
    re.I,
)


def _date_findings(sentence: str, package: _Package, lang: str, grounded: callable) -> tuple[list[FactFinding], list[DateMention]]:
    findings: list[FactFinding] = []
    mentions = extract_date_mentions(sentence, lang)
    if not mentions:
        return findings, mentions
    clauses: list[tuple[int, int]] = []
    cursor = 0
    for match in _CLAUSE_RE.finditer(sentence):
        clauses.append((cursor, match.start()))
        cursor = match.end()
    clauses.append((cursor, len(sentence)))
    title_refs = (_resolved_title_refs(sentence, package.all_works, lang)
                  if len(fold(sentence)) == len(sentence) else [])
    artist_refs = _artist_refs(sentence, package.all_works) if len(fold(sentence)) == len(sentence) else []
    for mention in mentions:
        clause = next(((a, b) for a, b in clauses if a <= mention.start < b), (0, len(sentence)))
        strong = {id(w): w for w, s, _ in title_refs if clause[0] <= s < clause[1]}
        # "Whistler's 1872 ..." ties the date to that artist's work in this package.
        prefix = sentence[max(clause[0], mention.start - 40) : mention.start]
        if re.search(r"['’]s?\s+(?:\w+\s+){0,2}$", prefix) or re.search(r"['’](?:n?[ıiuü]n)\s+(?:\w+\s+){0,2}$", prefix):
            for work, s, e in artist_refs:
                if clause[0] <= s < mention.start and mention.start - e <= 40:
                    strong[id(work)] = work
        if strong and not any(_date_fits_work(mention, w) for w in strong.values()) and _PROVENANCE_RE.search(
            sentence[clause[0]:clause[1]]
        ):
            # "hung in Vienna from 1697 to 1962" dates the work's history, not its making;
            # such a date is reported (unless grounded) but is not a creation-date error.
            if not grounded(mention, 0):
                findings.append(FactFinding("unsourced_date", UNVERIFIED, lang,
                                            f"{mention.label()} is a provenance date with no source", sentence[:160]))
        elif strong and not any(_date_fits_work(mention, w) for w in strong.values()):
            expected = "; ".join(f"{w.title[:50]} ({w.date_text or 'undated'})" for w in strong.values())
            code = "century_mismatch" if mention.kind == "c" else "date_mismatch"
            findings.append(FactFinding(code, ERROR, lang, f"prose says {mention.label()}; {expected}", sentence[:160]))
        elif not strong and not grounded(
            mention, APPROX_TOLERANCE_YEARS if _approximate_context(sentence, mention) else 0
        ):
            findings.append(FactFinding("unsourced_date", UNVERIFIED, lang,
                                        f"{mention.label()} matches no work date or source", sentence[:160]))
    return findings, mentions


def _keeps_qualifier(text: str, work: _Work) -> bool:
    """True when ``text`` (EN or TR) keeps some attribution hedge for ``work``.

    The qualifier may be kept verbatim in English inside Turkish text ("After Jean
    Restout"), so both hedge vocabularies apply to both languages.
    """
    folded = fold(text)
    if _EN_HEDGE_RE.search(text) or _TR_HEDGE_RE.search(text) or _TR_HEDGE_RE.search(folded):
        return True
    first = fold(work.qualifier).split()[:1]
    if first and first[0] not in {"?", ")"} and re.search(rf"(?<![a-z]){re.escape(first[0])}(?![a-z])", folded):
        return True
    return any(re.search(rf"\b(?:after|naar|nach)\s+(?:\w+\s+){{0,3}}{re.escape(s)}\b", folded) for s in work.surnames)


def _attribution_prose(sentences: Sequence[str], package: _Package, lang: str) -> list[FactFinding]:
    findings: list[FactFinding] = []
    qualified_only: dict[str, _Work] = {}

    def hedged(work: _Work) -> bool:
        return bool(work.qualifier or work.uncertain_mark)

    for work in package.all_works:
        for surname in work.surnames:
            if hedged(work) and not any(
                surname in other.surnames and not hedged(other) for other in package.all_works
            ):
                qualified_only[surname] = work
    if not qualified_only:
        return findings
    for sentence in sentences:
        folded = fold(sentence)
        for surname, work in qualified_only.items():
            if re.search(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", folded):
                if not _keeps_qualifier(sentence, work):
                    if work.qualifier:
                        code, what = "attribution_qualifier_dropped", "the qualifier"
                    else:
                        code, what = "attribution_uncertainty_dropped", "saying the attribution is uncertain"
                    findings.append(FactFinding(code, ERROR, lang,
                                                f"'{work.title[:60]}' is '{work.artist_raw}', prose names "
                                                f"{surname.title()} without {what}", sentence[:160]))
                    break
    return findings


_MEDIUM_TERMS_EN = (
    "oil", "tempera", "fresco", "watercolor", "watercolour", "gouache", "ink", "etching", "engraving",
    "woodcut", "woodblock", "lithograph", "pastel", "charcoal", "chalk", "graphite", "bronze", "marble",
    "canvas", "panel", "copper", "silk", "vellum", "parchment", "enamel", "lacquer", "mezzotint",
    "drypoint", "aquatint", "albumen", "daguerreotype", "terracotta", "porcelain", "gold leaf",
)
_MEDIUM_TERMS_TR = (
    ("yağlıboya", "oil"), ("yagliboya", "oil"), ("tempera", "tempera"), ("fresk", "fresco"),
    ("suluboya", "water"), ("guaj", "gouache"), ("mürekkep", "ink"), ("gravür", "engrav"), ("oyma baskı", "engrav"),
    ("ağaç baskı", "wood"), ("taş baskı", "lithograph"), ("litografi", "lithograph"), ("pastel", "pastel"),
    ("karakalem", "charcoal"), ("kömür", "charcoal"), ("tebeşir", "chalk"), ("bronz", "bronze"),
    ("mermer", "marble"), ("tuval", "canvas"), ("ahşap pano", "panel"), ("bakır", "copper"),
    ("ipek", "silk"), ("parşömen", "parchment"), ("emaye", "enamel"), ("lake", "lacquer"),
)


def _medium_findings(sentence: str, package: _Package, lang: str) -> list[FactFinding]:
    corpus = fold(" ".join([*(f"{w.medium} {w.source_text}" for w in package.all_works), package.topic_text]))
    folded = fold(sentence)
    terms = (
        [(t, t) for t in _MEDIUM_TERMS_EN]
        if lang != "tr"
        else [(fold(tr), en) for tr, en in _MEDIUM_TERMS_TR]
    )
    findings: list[FactFinding] = []
    for term, evidence in terms:
        if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", folded):
            stem = evidence[:5] if len(evidence) > 5 else evidence
            if not re.search(rf"(?<![a-z]){re.escape(stem)}", corpus):
                findings.append(FactFinding("unsourced_medium", UNVERIFIED, lang,
                                            f"'{term}' is not in any work's medium or source", sentence[:160]))
    return findings


_EN_COMMON_CAPS = {
    "i", "a", "an", "the", "this", "that", "these", "those", "his", "her", "its", "their", "in", "on", "at",
    "by", "for", "from", "with", "across", "each", "both", "one", "two", "three", "four", "five", "six",
    "which", "what", "where", "when", "how", "who", "why", "here", "there", "look", "see", "swipe", "save",
    "artfolio", "cover", "slide", "while", "after", "before", "as", "if", "but", "and", "or", "every",
    "some", "between", "through", "within", "where", "together", "today", "once", "now",
}
_NUMBER_WORDS = {**{k: v for k, v in _EN_UNITS.items() if v >= 2}, **_EN_TENS, "hundred": 100, "thousand": 1000, "dozen": 12}


def _unsourced_claims(sentence: str, package: _Package, corpus_tokens: set[str], counts: set[int]) -> list[str]:
    """Proper names and numbers in an English sentence that no source mentions."""
    missing: list[str] = []
    stripped = re.sub(r"[\"“”‘’']", " ", sentence)
    matches = list(re.finditer(r"[^\W_]+(?:-[^\W_]+)*", stripped))
    words = [m.group(0) for m in matches]
    entities: list[list[str]] = []
    current: list[str] = []
    for index, word in enumerate(words):
        if current and index and stripped[matches[index - 1].end() : matches[index].start()].strip():
            entities.append(current)  # punctuation between words ends a name
            current = []
        is_cap = word[:1].isupper() and not word.isupper() or (word.isupper() and len(word) > 1 and not word.isdigit())
        if is_cap and fold(word) not in {"of", "the", "and"}:
            current.append(word)
            continue
        if current and fold(word) in {"of", "de", "van", "von", "la", "le", "del", "da", "di"} and index + 1 < len(words) and words[index + 1][:1].isupper():
            current.append(word)
            continue
        if current:
            entities.append(current)
            current = []
    if current:
        entities.append(current)
    first_word = words[0] if words else ""
    for entity in entities:
        significant: list[str] = []
        for position, word in enumerate(entity):
            if position == 0 and word is first_word:
                continue  # a capitalised first word is usually just the start of the sentence
            for part in fold(word).split("-"):
                if len(part) >= 3 and part not in _EN_COMMON_CAPS and part not in _NAME_PARTICLES:
                    significant.append(part)
        unsupported = [w for w in significant if not _token_supported(w, corpus_tokens)]
        if unsupported:
            missing.append(" ".join(entity))
    for match in re.finditer(r"(?<![\w#])(\d{1,3}(?:,\d{3})*|\d+)(?![\w])", sentence):
        value = int(match.group(1).replace(",", ""))
        if 1000 <= value <= 2099:
            continue  # dates are handled by the date rules
        if value in counts or match.group(1) in corpus_tokens:
            continue
        missing.append(match.group(1))
    without_dates = sentence
    for mention in reversed(extract_date_mentions(sentence, "en")):
        without_dates = without_dates[: mention.start] + " " + without_dates[mention.end :]
    for word in re.findall(r"[a-z]+", fold(without_dates)):
        value = _NUMBER_WORDS.get(word)
        if value is None or value in counts or word in corpus_tokens or str(value) in corpus_tokens:
            continue
        if word in {"one"} or re.search(
            rf"\b{word}\s+(?:or\s+(?:more|fewer|so)|months|weeks|days|hours|seasons)\b", fold(sentence)
        ):
            continue
        missing.append(word)
    return missing


_DEMONYMS: dict[str, tuple[str, ...]] = {
    "dutch": ("netherlands", "holland", "amsterdam", "haarlem", "leiden", "utrecht", "delft", "rijksmuseum"),
    "flemish": ("flanders", "antwerp", "bruges", "brussels", "ghent", "netherlands"),
    "french": ("france", "paris"),
    "italian": ("italy", "venice", "florence", "rome", "naples", "milan", "siena"),
    "venetian": ("venice", "venezia"),
    "spanish": ("spain", "madrid", "seville"),
    "german": ("germany", "berlin", "munich", "nuremberg"),
    "english": ("england", "london", "britain"),
    "british": ("britain", "england", "london", "scotland"),
    "american": ("america", "united states", "usa"),
    "japanese": ("japan", "edo", "tokyo", "kyoto"),
    "chinese": ("china", "qing", "ming"),
    "korean": ("korea", "joseon"),
    "indian": ("india", "mughal", "rajput"),
    "danish": ("denmark", "copenhagen"),
    "russian": ("russia", "moscow"),
    "persian": ("iran", "persia"),
    # Museum short names writers use for the holding institution.
    "met": ("metropolitan",),
    "rijks": ("rijksmuseum",),
    "aic": ("art institute of chicago", "chicago"),
    "nga": ("national gallery",),
    "smk": ("statens museum",),
    "mia": ("minneapolis",),
    "cma": ("cleveland",),
}


def _token_supported(token: str, corpus_tokens: set[str]) -> bool:
    if token in corpus_tokens:
        return True
    if any(all(part in corpus_tokens for part in alias.split()) for alias in _DEMONYMS.get(token, ())):
        return True
    # Light stemming so "Venetian" meets "Venice" and "Dutch" meets "Dutch,": compare a
    # five-letter prefix for longer words only.
    if len(token) >= 6:
        prefix = token[:5]
        return any(t.startswith(prefix) for t in corpus_tokens if len(t) >= 5)
    return False


# ------------------------------------------------------------------ main entry point
def _topic_text(topic: Mapping[str, Any] | str | None) -> str:
    """Owner-approved topic title plus its date constraints (the works satisfy them)."""
    if not isinstance(topic, Mapping):
        return str(topic or "")
    criteria = topic.get("selection_criteria") if isinstance(topic.get("selection_criteria"), Mapping) else {}
    parts = [_first_text(topic.get("title_en"))]
    for source in (criteria, topic):
        exact = source.get("exact_year")
        if exact:
            parts.append(str(exact))
        span = source.get("year_range")
        if isinstance(span, (list, tuple)) and len(span) == 2 and all(isinstance(v, int) for v in span):
            parts.append(f"{span[0]}-{span[1]}")
    return " ".join(p for p in parts if p)



def check_caption_texts(
    caption_en: str,
    caption_tr: str,
    artworks: Sequence[Mapping[str, Any]],
    *,
    cover_artwork: Mapping[str, Any] | None = None,
    research_context: Mapping[str, Any] | None = None,
    topic: Mapping[str, Any] | None = None,
) -> CaptionFactReport:
    research = _research_texts(research_context)
    topic_text = _topic_text(topic)
    package = _Package(
        works=[_build_work(a, research) for a in artworks],
        cover=_build_work(cover_artwork, research) if isinstance(cover_artwork, Mapping) else None,
        topic_text=topic_text,
    )
    corpus = package.source_corpus()
    corpus_tokens = set(_tokens(corpus))
    corpus_years: set[int] = set()
    corpus_centuries: set[int] = set()
    for work in package.all_works:
        corpus_years |= work.source_years
        if work.interval:
            for year in range(work.interval[0], work.interval[1] + 1):
                corpus_years.add(year)
    for year in corpus_years:
        corpus_centuries.update(_centuries_of(year))
    for mention in extract_date_mentions(package.topic_text, "en"):
        if mention.kind == "y":
            corpus_years.update(range(mention.lo, mention.hi + 1))
    for year in corpus_years:
        corpus_centuries.update(_centuries_of(year))
    for mention in extract_date_mentions(corpus, "en"):
        if mention.kind == "c":
            corpus_centuries.add(mention.lo)
    counts = {len(package.works), len(package.all_works)}
    counts |= {len({w.artist_display for w in package.all_works if w.artist_display})}
    counts |= {len({w.museum for w in package.all_works if w.museum})}

    def grounded(mention: DateMention, tolerance: int = 0) -> bool:
        if mention.kind == "c":
            return mention.lo in corpus_centuries
        return any(mention.lo - tolerance <= year <= mention.hi + tolerance for year in corpus_years)

    errors: list[FactFinding] = []
    unverified: list[FactFinding] = []
    checked = {"captions": 0, "credit_lines": 0, "sentences": 0, "date_mentions": 0}
    en_keys: set[tuple[str, int, int]] = set()

    for lang, caption in (("en", caption_en), ("tr", caption_tr)):
        if not str(caption or "").strip():
            continue
        checked["captions"] += 1
        sections = _split_caption(caption)
        findings: list[FactFinding] = []
        findings.extend(_leaks(caption, lang))
        for paragraph in sections.prose:
            findings.extend(_verbatim_leaks(paragraph, package, lang))
        for index, text in sections.credits:
            checked["credit_lines"] += 1
            findings.extend(_check_credit(index, text, package, lang))
        sentences = _sentences(sections.prose)
        checked["sentences"] += len(sentences)
        for sentence in sentences:
            date_findings, mentions = _date_findings(sentence, package, lang, grounded)
            checked["date_mentions"] += len(mentions)
            if lang == "en":
                en_keys |= {m.key for m in mentions}
                findings.extend(date_findings)
            else:
                for finding in date_findings:
                    if finding.code == "unsourced_date":
                        continue  # judged below against the English caption
                    findings.append(finding)
                for mention in mentions:
                    tolerance = APPROX_TOLERANCE_YEARS if _approximate_context(sentence, mention) else 0
                    if mention.key not in en_keys and not grounded(mention, tolerance):
                        findings.append(FactFinding("tr_en_date_mismatch", ERROR, "tr",
                                                    f"Turkish says {mention.label()}, which is neither in the "
                                                    "English caption nor in any source", sentence[:160]))
            findings.extend(_named_artist_mismatch(sentence, package, lang))
            findings.extend(_medium_findings(sentence, package, lang))
            if lang == "en" and not _leaks(sentence, lang):
                # A leaked sentence is already an error; its catalogue counts need no second report.
                missing = _unsourced_claims(sentence, package, corpus_tokens, counts)
                if missing:
                    findings.append(FactFinding("unsourced_claim", UNVERIFIED, lang,
                                                "no source for: " + ", ".join(dict.fromkeys(missing)), sentence[:160]))
        findings.extend(_attribution_prose(sentences, package, lang))
        for finding in findings:
            (errors if finding.severity == ERROR else unverified).append(finding)

    return CaptionFactReport(errors=tuple(_dedupe(errors)), unverified=tuple(_dedupe(unverified)), checked=checked)


def _dedupe(findings: Iterable[FactFinding]) -> list[FactFinding]:
    seen: set[tuple[str, str, str]] = set()
    out: list[FactFinding] = []
    for finding in findings:
        key = (finding.code, finding.lang, finding.detail)
        if key not in seen:
            seen.add(key)
            out.append(finding)
    return out


def check_caption_facts(package: Mapping[str, Any]) -> CaptionFactReport:
    """Fact check a Studio manifest or a curation run record (``caption``/``caption_en``,
    ``caption_tr``, ``artworks`` + ``cover_artwork`` or ``works`` with slots)."""
    artworks, cover = _package_artworks(package)
    caption_en = str(package.get("caption") or package.get("caption_en") or "")
    caption_tr = str(package.get("caption_tr") or "")
    research = package.get("research_context")
    topic = package.get("topic")
    if not isinstance(topic, Mapping):
        # Run records keep the approved topic title as a plain field.
        profile = package.get("profile") if isinstance(package.get("profile"), Mapping) else {}
        topic = {"title_en": _first_text(package.get("topic_title"), package.get("theme_title"), package.get("headline"),
                                         topic if isinstance(topic, str) else ""),
                 "year_range": profile.get("year_range"), "exact_year": profile.get("exact_year")}
    return check_caption_texts(
        caption_en,
        caption_tr,
        artworks,
        cover_artwork=cover,
        research_context=research if isinstance(research, Mapping) else None,
        topic=topic if isinstance(topic, Mapping) else None,
    )
