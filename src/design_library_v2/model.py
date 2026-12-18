"""Inputs of the V2 designs: the post (headline, copy, works) and optional design data.

``PostData`` holds everything a design may show. Copy comes from the package or curated
spec, work fields from museum records (``records.py``), and the topic-specific extras
(an absent work, glossary term, route, pins, ...) only from a design spec written and
checked by a person (``data/design_library_v2/specs/<key>.json``). A design whose inputs
are missing is never offered (``registry.requirements``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image

from src.design_library_v2.records import MuseumFacts, cm_text

_YEAR = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")
_SHORT_CUT = re.compile(r",\s+from\b|\s+\(|:\s|,\s+(?:for|in|after)\b", re.I)


def viewer_text(text: str | None) -> str:
    """House punctuation for viewer copy: no em dashes, ranges spelled with 'to'."""
    s = (text or "").strip().replace("—", ", ")
    s = re.sub(r"\b(1\d{3})\s*[–-]\s*(\d{2,4})\b", r"\1 to \2", s)
    s = s.replace(" – ", " to ").replace("–", " to ")
    return re.sub(r"\s{2,}", " ", s)


def viewer_date(text: str | None) -> str:
    """'c. 1831–33' -> 'c. 1831 to 33', '1833/34' -> '1833 to 34'."""
    s = viewer_text(text)
    return re.sub(r"\b(1\d{3})/(\d{2,4})\b", r"\1 to \2", s)


def first_year(text: str | None) -> int | None:
    m = _YEAR.search(str(text or ""))
    return int(m.group(1)) if m else None


def short_title(title: str, limit: int = 40) -> str:
    """Catalogue title up to the series clause: 'Nihonbashi, from the series ...' -> 'Nihonbashi'."""
    t = viewer_text(title).strip().strip('"')
    m = _SHORT_CUT.search(t)
    if m and m.start() > 2:
        t = t[: m.start()]
    t = t.strip(" ,.")
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].strip(" ,.")
    return t


@dataclass
class Work:
    cid: str
    title: str
    artist: str
    date_text: str
    museum: str
    image: Path
    facts: MuseumFacts = field(default_factory=MuseumFacts)
    culture: str = ""
    focal: tuple[float, float] = (0.5, 0.5)
    label: str | None = None  # short display label; the design spec may override
    img_w: int = 0
    img_h: int = 0

    def __post_init__(self) -> None:
        self.image = Path(self.image)
        if not self.img_w and self.image.is_file():
            with Image.open(self.image) as im:
                self.img_w, self.img_h = im.size

    @property
    def aspect(self) -> float:
        return self.img_w / self.img_h if self.img_h else 1.0

    @property
    def year(self) -> int | None:
        return first_year(self.date_text)

    @property
    def date(self) -> str:
        return viewer_date(self.date_text)

    @property
    def short_date(self) -> str:
        """The date without publication notes: 'ca. 1815 to 19 (published 1864)' -> 'ca. 1815 to 19'."""
        return self.date.split(" (")[0].strip(" ,;")

    @property
    def credit(self) -> str:
        """'Short title, date' without repeating a year the museum title already carries."""
        d = self.short_date
        return self.short if not d or (self.year and str(self.year) in self.short) else f"{self.short}, {d}"

    @property
    def short(self) -> str:
        return viewer_text(self.label) if self.label else short_title(self.title)

    @property
    def dims(self) -> str | None:
        f = self.facts
        return cm_text(f.height_cm, f.width_cm) if f.height_cm and f.width_cm else None

    @property
    def uri(self) -> str:
        return self.image.resolve().as_uri()


@dataclass
class PostData:
    key: str
    headline: str
    kicker: str
    caption: str
    cover: Work
    works: list[Work]
    data: dict[str, Any] = field(default_factory=dict)
    handle: str = "@artfolio.db"

    # ---- derived -------------------------------------------------------------
    @property
    def all_works(self) -> list[Work]:
        """Cover plus inner works in date order (undated last, stable)."""
        items = [self.cover, *self.works]
        return sorted(items, key=lambda w: (w.year is None, w.year or 0))

    @property
    def paragraphs(self) -> list[str]:
        """Caption prose: paragraphs before the credit block and hashtags, house punctuation."""
        out = []
        for para in re.split(r"\n\s*\n", self.caption or ""):
            p = " ".join(para.split())
            if not p or p.startswith("#") or p.startswith("Images:") or p.startswith("Cover:") or re.match(r"^\d+\.\s", p):
                continue
            if re.search(r"\.\s+[A-Z][\w .'-]+,\s+[a-z]+\.(?:edu|org|com)", p) or re.search(r"(artic\.edu|metmuseum|clevelandart)", p):
                continue
            out.append(viewer_text(p))
        return out

    @property
    def artist(self) -> str | None:
        names = {w.artist for w in [self.cover, *self.works] if w.artist}
        return next(iter(names)) if len(names) == 1 else None

    @property
    def life(self) -> tuple[int, int] | None:
        """Maker's life years: the design spec first, else museum records that agree."""
        spec = self.data.get("artist") or {}
        if spec.get("born") and spec.get("died"):
            return int(spec["born"]), int(spec["died"])
        if not self.artist:
            return None
        pairs = {(w.facts.artist_born, w.facts.artist_died) for w in [self.cover, *self.works]
                 if w.facts.artist_born and w.facts.artist_died}
        return next(iter(pairs)) if len(pairs) == 1 else None

    @property
    def museums(self) -> list[str]:
        seen: list[str] = []
        for w in [self.cover, *self.works]:
            if w.museum and w.museum not in seen:
                seen.append(w.museum)
        return seen

    @property
    def absent(self) -> Mapping[str, Any] | None:
        """The work the post leaves out on purpose (design spec only)."""
        return self.data.get("absent") or None

    def work(self, cid: str | None) -> Work | None:
        for w in [self.cover, *self.works]:
            if w.cid == cid:
                return w
        return None

    def distinct_years(self) -> int:
        return len({w.year for w in self.all_works if w.year})

    def span(self) -> tuple[int, int] | None:
        years = [w.year for w in self.all_works if w.year]
        return (min(years), max(years)) if years else None


def numbers_to_words(n: int) -> str:
    small = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
             "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
    tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
    if n < 20:
        return small[n]
    if n < 100:
        return tens[n // 10] + ("" if n % 10 == 0 else "-" + small[n % 10])
    return str(n)


def pick(seq: Sequence[Work], n: int) -> list[Work]:
    return list(seq)[:n]
