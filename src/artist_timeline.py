"""Artist life timeline slide for single-artist carousels (owner decision 2026-12-15, backlog #99).

Only museum-stated facts go on the slide: the artist's birth and death years as a museum
record states them, and the carousel's own works at their museum dates. Nothing is inferred
or written by a model, so the slide needs no separate fact check.

Life dates come from the museum records the library keeps (``artwork_source_records``):

* The Met: ``artistBeginDate`` / ``artistEndDate``;
* Cleveland: ``creators[].birth_year`` / ``death_year`` (the creator whose name matches);
* Mia: ``life_date`` ("Italian (Venice), 1571-1610"); an uncertain year such as "1488/90" is
  not used.

Every record of the artist in the library is read (not only the carousel's works), with the
artist's known name forms (``src.artist_aliases``). The dates are used only when the records
agree; any disagreement, or a work dated outside the life span, means no slide.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.artist_aliases import artist_alias, artist_headline_terms, artist_name_forms
from src.artwork_metadata import display_title
from src.text_folding import fold_diacritics

LIFE_SOURCES = ("museum:met", "museum:cleveland", "museum:mia")
SOURCE_NAMES = {"museum:met": "The Metropolitan Museum of Art", "museum:cleveland": "Cleveland Museum of Art",
                "museum:mia": "Minneapolis Institute of Art"}
MIN_WORKS = 3
MAX_LIFESPAN = 105
_YEAR = re.compile(r"(?<!\d)(\d{3,4})(?!\d)")
_RANGE = re.compile(r"(?<![\d/])(\d{3,4})\s*[–\-]\s*(\d{3,4})(?![\d/])")
_PAREN = re.compile(r"\s*\(([^)]*)\)\s*")


@dataclass(frozen=True)
class LifeDates:
    birth: int
    death: int
    sources: tuple[str, ...]  # museum names whose records state these dates
    records: int


@dataclass(frozen=True)
class TimelineEvent:
    year: int
    label: str  # "c. 1597" or "1597"
    title: str


@dataclass(frozen=True)
class ArtistTimeline:
    artist: str
    life: LifeDates
    events: tuple[TimelineEvent, ...]


def _norm(name: object) -> str:
    return " ".join(fold_diacritics(str(name or "")).casefold().replace(".", " ").split())


def name_keys(name: str) -> set[str]:
    """Folded forms that count as the same artist, with and without a museum's parenthesis."""
    keys = {_norm(form) for form in artist_name_forms(name)}
    entry = artist_alias(name)
    if entry is not None:
        keys.update(_norm(form) for form in entry.known_as)
    return {k for k in keys if k}


def record_name_matches(record_name: object, keys: set[str]) -> bool:
    text = str(record_name or "")
    inner = _PAREN.findall(text)
    outer = _PAREN.sub(" ", text)
    return any(_norm(candidate) in keys for candidate in (text, outer, *inner))


def same_artist_work(record_name: object, artist: str, keys: set[str]) -> bool:
    """A carousel work by ``artist``: an exact name form, or the artist's known-as name or
    surname as a whole word ("Jacques Louis David", "Goya (Francisco de Goya y Lucientes)").
    Only used for the carousel's own works, never to read life dates."""
    if record_name_matches(record_name, keys):
        return True
    words = set(_norm(record_name).replace("-", " ").split())
    return any(set(term.replace("-", " ").split()) <= words for term in artist_headline_terms(artist))


def _year(value: object) -> int | None:
    match = _YEAR.fullmatch(str(value or "").strip())
    return int(match.group(1)) if match else None


def life_from_payload(source: str, payload: Mapping[str, Any], keys: set[str]) -> tuple[int, int] | None:
    """(birth, death) as one museum record states them for the artist, or None."""
    if source == "museum:met":
        if not record_name_matches(payload.get("artistDisplayName"), keys):
            return None
        birth, death = _year(payload.get("artistBeginDate")), _year(payload.get("artistEndDate"))
    elif source == "museum:cleveland":
        for creator in payload.get("creators") or []:
            if isinstance(creator, Mapping) and record_name_matches(creator.get("description") or creator.get("name")
                                                                   or creator.get("role_name"), keys):
                birth, death = _year(creator.get("birth_year")), _year(creator.get("death_year"))
                break
        else:
            return None
    elif source == "museum:mia":
        if not record_name_matches(payload.get("artist"), keys):
            return None
        match = _RANGE.search(str(payload.get("life_date") or ""))
        birth, death = (int(match.group(1)), int(match.group(2))) if match else (None, None)
    else:
        return None
    if birth is None or death is None or not 0 < death - birth <= MAX_LIFESPAN:
        return None
    return birth, death


def life_dates(artist: str, rows: Iterable[tuple[str, str, str]]) -> LifeDates | None:
    """Agreeing life dates from ``(source, artist_name, payload_json)`` rows, or None."""
    keys = name_keys(artist)
    found: list[tuple[tuple[int, int], str]] = []
    for source, record_artist, payload_json in rows:
        if record_artist and not record_name_matches(record_artist, keys):
            continue
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, Mapping):
            pair = life_from_payload(source, payload, keys)
            if pair is not None:
                found.append((pair, source))
    if not found:
        return None
    counts = Counter(pair for pair, _ in found)
    if len(counts) > 1:
        return None  # the museums disagree: no slide rather than a guess
    (birth, death), = counts
    sources = tuple(sorted({SOURCE_NAMES[s] for _, s in found}))
    return LifeDates(birth, death, sources, len(found))


def load_life_dates(artist: str, db_path: Path) -> LifeDates | None:
    """Read the library's museum records for ``artist`` (read-only)."""
    uri = f"file:{Path(db_path).resolve()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        surname = artist.split()[-1] if artist.split() else artist
        rows = conn.execute(
            "SELECT s.source, n.artist_name, s.payload_json FROM normalized_artworks n "
            "JOIN artwork_source_records s ON s.canonical_id = n.canonical_id "
            f"WHERE s.source IN ({','.join('?' * len(LIFE_SOURCES))}) AND n.artist_name LIKE ?",
            (*LIFE_SOURCES, f"%{surname}%"),
        ).fetchall()
    return life_dates(artist, rows)


TITLE_MAX = 46
_SERIES = re.compile(r",?\s+from (?:the|an?)\b[^,]*?\b(?:series|album|book|set)\b.*$", re.IGNORECASE)


def timeline_title(raw: object) -> str:
    """One-line title for a timeline row: museum core title without series or parentheses."""
    title = display_title(raw)  # short core title, museum dashes as ", " (K7)
    title = _SERIES.sub("", re.sub(r"\s*\([^()]*\)", "", title))
    title = " ".join(title.split()).rstrip(" ,;:")
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"
    return title


# The only date forms a row can show: a bare year, or a year the museum marks circa or gives as a range.
_WORK_DATE = re.compile(r"(c\.|ca\.|circa|about)?\s*(\d{4})(\s*[/–-]\s*(?:c\.|ca\.|circa)?\s*\d{1,4})?", re.IGNORECASE)


def work_event(artwork: Mapping[str, Any]) -> TimelineEvent | None:
    """The row for one work, or None (no slide) when its date is not a year, circa year or range:
    "1650s", "after 1650" or "probably 1650" must never be shown as 1650."""
    date = str(artwork.get("date") or artwork.get("creation_date") or artwork.get("year") or "").strip()
    match = _WORK_DATE.fullmatch(date)
    if not match:
        return None
    circa = bool(match.group(1) or match.group(3))
    year = int(match.group(2))
    title = timeline_title(artwork.get("title"))
    return TimelineEvent(year, f"c. {year}" if circa else str(year), title) if title else None


def museum_spelling(artist: str, artworks: Sequence[Mapping[str, Any]]) -> str:
    """``artist`` as the carousel's works spell it when only accents differ: a topic record may say
    "Jean-Francois Millet" where the museum, the cover and the credit say "Jean-François Millet"."""
    forms = [artist, *(str(art.get("artist") or art.get("artist_name") or "").strip() for art in artworks)]
    same = [form for form in forms if fold_diacritics(form) == fold_diacritics(artist)]
    # The most accented form wins; max keeps the first of equals, so the topic's own spelling stays.
    return max(same, key=lambda form: sum(not char.isascii() for char in form))


def build_timeline(artist: str, artworks: Sequence[Mapping[str, Any]], life: LifeDates | None) -> ArtistTimeline | None:
    """The slide's content, or None when it would not be complete and consistent."""
    if life is None:
        return None
    keys = name_keys(artist)
    events = []
    for art in artworks:
        if not same_artist_work(art.get("artist") or art.get("artist_name"), artist, keys):
            return None  # a timeline of one life only fits a single-artist carousel
        event = work_event(art)
        if event is None or not life.birth < event.year <= life.death:
            return None
        events.append(event)
    if len(events) < MIN_WORKS:
        return None
    events.sort(key=lambda e: (e.year, e.title))
    return ArtistTimeline(artist=museum_spelling(artist, artworks), life=life, events=tuple(events))


# ------------------------------------------------------------------ slide
PALETTE = dict(ground="#F2EDE2", ink="#111317", muted="#4B4943", accent="#8E3B1E", hairline="#CFC6B4")
AXIS_X, AXIS_TOP, AXIS_BOTTOM = 170, 470, 1170
MIN_GAP = 74  # px between event rows so two lines of text never touch


def _positions(timeline: ArtistTimeline) -> list[float]:
    """Row tops on the axis: by year where they fit, pushed apart, squeezed back if needed."""
    life = timeline.life
    span = max(1, life.death - life.birth)
    top, bottom = AXIS_TOP + 70, AXIS_BOTTOM - 110
    ys = [top + (bottom - top) * (e.year - life.birth) / span for e in timeline.events]
    for i in range(1, len(ys)):
        ys[i] = max(ys[i], ys[i - 1] + MIN_GAP)
    overflow = ys[-1] - bottom if ys else 0
    if overflow > 0:
        ys = [y - overflow for y in ys]
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(ys[i], ys[i + 1] - MIN_GAP)
        if ys[0] < top:  # too many rows for the axis: even spacing
            step = (bottom - top) / max(1, len(ys) - 1)
            ys = [top + step * i for i in range(len(ys))]
    return ys


def timeline_html(timeline: ArtistTimeline) -> str:
    from src.editorial_slides.engine import H, W, esc, page_html

    p = PALETTE
    life = timeline.life
    rows = []
    for event, y in zip(timeline.events, _positions(timeline)):
        rows.append(
            f'<div class="dot" style="top:{y + 14:.0f}px"></div>'
            f'<div class="ev" style="top:{y:.0f}px"><span class="yr">{esc(event.label)}</span>'
            f'<span class="tt" data-fit data-min="26">{esc(event.title)}</span></div>'
        )
    names = list(life.sources)
    source = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    css = f"""
.cv{{position:relative;width:{W}px;height:{H}px;background:{p['ground']};color:{p['ink']};overflow:hidden}}
.lab{{position:absolute;left:{AXIS_X - 70}px;top:120px;font:500 26px 'PlexMonoMed';letter-spacing:.18em;color:{p['accent']}}}
.head{{position:absolute;left:{AXIS_X - 70}px;right:90px;top:168px;height:{AXIS_TOP - 230}px;display:flex;flex-direction:column;justify-content:flex-end;gap:14px}}
.name{{font:400 92px/1.02 'Playfair';max-height:200px}}
.life{{font:400 44px 'Playfair';color:{p['muted']}}}
.axis{{position:absolute;left:{AXIS_X}px;top:{AXIS_TOP}px;width:3px;height:{AXIS_BOTTOM - AXIS_TOP}px;background:{p['hairline']}}}
.end{{position:absolute;left:{AXIS_X + 40}px;font:500 28px 'PlexMonoMed';color:{p['accent']};letter-spacing:.08em}}
.cap{{position:absolute;left:{AXIS_X - 9}px;width:21px;height:21px;border-radius:50%;background:{p['accent']}}}
.dot{{position:absolute;left:{AXIS_X - 7}px;width:17px;height:17px;border-radius:50%;background:{p['ink']}}}
.ev{{position:absolute;left:{AXIS_X + 40}px;right:90px;height:{MIN_GAP - 4}px;display:flex;gap:26px;align-items:baseline}}
.yr{{flex:0 0 190px;font:500 32px 'PlexMonoMed';color:{p['muted']}}}
.tt{{flex:1;font:italic 400 38px/1.1 'PlayfairItalic';white-space:nowrap;overflow:hidden}}
.src{{position:absolute;left:{AXIS_X - 70}px;right:90px;bottom:70px;font:400 26px 'PlexSans';color:{p['muted']}}}
"""
    body = f"""
<div class="lab">A LIFE IN THESE WORKS</div>
<div class="head"><div class="name" data-fit data-min="56">{esc(timeline.artist)}</div>
<div class="life">{life.birth}–{life.death}</div></div>
<div class="axis"></div>
<div class="cap" style="top:{AXIS_TOP - 9}px"></div><div class="end" style="top:{AXIS_TOP - 20}px">BORN {life.birth}</div>
{''.join(rows)}
<div class="cap" style="top:{AXIS_BOTTOM - 12}px"></div><div class="end" style="top:{AXIS_BOTTOM - 22}px">DIED {life.death}</div>
<div class="src">Life dates from the museum records of {esc(source)}.</div>
"""
    return page_html(css, body, p["ground"])


def render_timeline_slide(timeline: ArtistTimeline, out: Path, *, renderer: Any = None) -> dict[str, Any]:
    """Render the slide (JPEG, 1080x1350) and return the engine's QA probe."""
    from src.editorial_slides.engine import Renderer

    if renderer is not None:
        return renderer.render_html(timeline_html(timeline), out)
    with Renderer() as own:
        return own.render_html(timeline_html(timeline), out)
