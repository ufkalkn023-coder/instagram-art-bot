"""Carousel slides that show no artwork (owner decision 2026-12-15, the #99 timeline slide).

Every other slide shows one work, and the pipeline used to assume ``slides == works + 1``
(cover first). An info slide breaks that on purpose, so it is always named for what it is:

* Studio files carry ``INFO_SLIDE_MARKER`` in their name (``slide_08_info_timeline.jpg``);
  Studio's preflight calls count them from the names.
* Prepared Feed content carries ``info_slides`` entries ``{"index", "kind", "alt_text"}``
  (0-based positions in ``media_paths``); the publisher and the queues read them there,
  because queued assets are renamed ``media-N.jpg``.

An info slide is never the cover (index 0) and never counts as an artwork for history,
rights, repetition or credits.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

INFO_SLIDE_MARKER = "_info_"
INFO_SLIDE_KINDS = frozenset({"artist_timeline"})
MAX_INFO_ALT_CHARS = 1000  # Meta's alt_text limit


def info_slide_name(position: int, kind: str) -> str:
    """File name for an info slide at 1-based carousel ``position`` (``slide_08_info_timeline.jpg``)."""
    short = kind.removeprefix("artist_")
    return f"slide_{position:02d}{INFO_SLIDE_MARKER}{short}.jpg"


def is_info_slide_name(name: object) -> bool:
    return INFO_SLIDE_MARKER in Path(str(name)).name


def count_info_slides(paths: Iterable[object]) -> int:
    return sum(1 for path in paths if is_info_slide_name(path))


def validate_info_slides(entries: Sequence[Mapping[str, Any]], media_count: int) -> tuple[dict[str, Any], ...]:
    """Normalised entries, or ValueError: known kind, alt text, unique sorted positions past the cover."""
    normalised = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("Info slide entry must be an object")
        index, kind, alt = entry.get("index"), entry.get("kind"), entry.get("alt_text")
        if type(index) is not int or not 1 <= index < media_count:
            raise ValueError("Info slide index must point past the cover inside the carousel")
        if kind not in INFO_SLIDE_KINDS:
            raise ValueError("Unknown info slide kind")
        if not isinstance(alt, str) or not alt.strip() or len(alt) > MAX_INFO_ALT_CHARS:
            raise ValueError("Info slide needs an alt text of at most 1000 characters")
        normalised.append({"index": index, "kind": kind, "alt_text": alt.strip()})
    indices = [e["index"] for e in normalised]
    if indices != sorted(set(indices)):
        raise ValueError("Info slide positions must be unique and in order")
    return tuple(normalised)


def entries_from_manifest(manifest: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Studio manifest ``info_slides`` (by slide name) as Feed content entries (by position)."""
    slides = [str(name) for name in manifest.get("slides") or []]
    entries = []
    for item in manifest.get("info_slides") or []:
        name = str((item or {}).get("slide") or "")
        if name not in slides:
            raise ValueError(f"Info slide {name or '?'} is not in the package slides")
        entries.append({"index": slides.index(name), "kind": item.get("kind"), "alt_text": item.get("alt_text")})
    entries.sort(key=lambda e: e["index"])
    if count_info_slides(slides) != len(entries):
        raise ValueError("Every info slide file needs a manifest entry")
    return validate_info_slides(entries, len(slides))
