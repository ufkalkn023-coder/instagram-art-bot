"""Artwork input for slide designs: the record, its local image and viewer-safe credits."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from src.artwork_metadata import states_bce

PARTICLES = {"van", "von", "de", "del", "della", "da", "di", "le", "la", "du", "der", "ter"}
SHORT_NAMES = {"Rembrandt van Rijn": "Rembrandt", "Rembrandt Workshop": "Rembrandt"}
QUALIFIERS = (
    "Workshop or Circle of ",
    "Workshop of ",
    "Circle of ",
    "Attributed to ",
    "Follower of ",
    "After ",
    "Copy after ",
)
UNKNOWN_PREFIXES = ("unknown", "unidentified", "anonymous")
# "Vergós Workshop", "Rubens Studio": the trailing word names the shop, not the person
TRAILING_QUALIFIERS = ("workshop", "studio", "school", "circle", "follower", "followers", "atelier")
# "Titian and Workshop", "Raphael; and workshop", "Rembrandt van Rijn and Studio of Rembrandt van
# Rijn": what follows the artist is the shop, and the credit line on the slide still names it
JOINED_SHOP = re.compile(
    r"\s*[;,]?\s+(?:and|with)\s+(?:(?:his|her|the)\s+)?(?:workshop|studio|atelier|assistants?)\b.*$", re.IGNORECASE
)
# "Jan van Kessel the Elder", "Willem van de Velde II": generation markers are not the surname
GENERATION_MARKERS = ("the", "elder", "younger", "i", "ii", "iii", "iv", "jr", "jr.", "sr", "sr.", "de oude", "de jonge")


def clean(text: str | None) -> str:
    """Viewer copy cleanup: no em dashes, en dashes become plain hyphens or 'to'."""
    s = (text or "").strip()
    s = s.replace("\u2014", ", ").replace(" \u2013 ", " to ")
    s = re.sub(r"(\d)\u2013(\d)", r"\1-\2", s)
    return s.replace("\u2013", "-")


def is_unidentified(artist: str | None) -> bool:
    base = (artist or "").strip().lower()
    return not base or base.startswith(UNKNOWN_PREFIXES)


def surname(artist: str, culture: str = "") -> str:
    """Short display name for monumental type.

    Qualified attributions keep the full name (never a fragment such as 'MARYAM'),
    unidentified makers fall back to the first culture word.
    """
    base = JOINED_SHOP.sub("", artist.split(",")[0].split(" (")[0].strip())
    if is_unidentified(base):
        cult = clean(culture).split(",")[0].split(" ")[0]
        return cult or "Anonymous"
    for q in QUALIFIERS:
        if base.startswith(q):
            return base[len(q):]
    if base in SHORT_NAMES:
        return SHORT_NAMES[base]
    parts = base.split(" ")
    while len(parts) > 1 and (
        parts[-1].lower() in TRAILING_QUALIFIERS or parts[-1].lower().rstrip(",") in GENERATION_MARKERS
    ):
        parts = parts[:-1]
    if len(parts) == 1:
        return parts[0]
    i = len(parts) - 1
    while i > 0 and parts[i - 1].lower() in PARTICLES:
        i -= 1
    return " ".join(parts[i:])


@dataclass(frozen=True)
class Credits:
    title: str
    artist: str
    date: str
    surname: str
    year: str
    museum: str
    kind: str
    artist_identified: bool

    def line(self, sep: str = ", ") -> str:
        """Artist and date joined by ``sep``; no dangling separator when either is missing."""
        return sep.join(p for p in (self.artist, self.date) if p)

    def paren(self) -> str:
        """'Artist (date)', or just the artist when the date is unknown."""
        return f"{self.artist} ({self.date})" if self.date else self.artist


def credits_for(record: Mapping[str, Any]) -> Credits:
    raw_artist = clean(record.get("artist_name") or "")
    identified = not is_unidentified(raw_artist)
    artist = raw_artist
    if not identified:
        cult = clean(record.get("culture") or "")
        artist = f"Unidentified {cult} maker" if cult else "Unidentified maker"
    title = clean(record.get("display_title") or record.get("title") or "Untitled")
    date = clean(record.get("creation_date") or "")
    year = "" if states_bce(date) else (re.findall(r"1\d{3}", date) or [""])[0]
    return Credits(
        title=title,
        artist=artist,
        date=date,
        surname=surname(raw_artist if identified else "", record.get("culture") or ""),
        year=year,
        museum=clean(record.get("museum_name") or ""),
        kind=clean(record.get("classification") or ""),
        artist_identified=identified,
    )


LICENCE_LABELS = {"CC0-1.0": "Open access, CC0", "PDM-1.0": "Public domain", "OPEN_ACCESS": "Open access"}


@dataclass(frozen=True)
class SlideWork:
    """One verified artwork ready for a slide: museum record plus a local image path."""

    record: Mapping[str, Any]
    path: Path
    credits: Credits = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))
        object.__setattr__(self, "credits", credits_for(self.record))

    @classmethod
    def from_record(cls, record: Mapping[str, Any], path: str | Path | None = None) -> "SlideWork":
        p = path or record.get("local_path")
        if not p:
            raise ValueError("artwork record has no local image path")
        return cls(record=dict(record), path=Path(p))

    @property
    def cid(self) -> str:
        return str(self.record.get("canonical_id") or self.path.stem)

    @property
    def licence(self) -> str:
        return LICENCE_LABELS.get(str(self.record.get("image_license") or ""), "Open access")
