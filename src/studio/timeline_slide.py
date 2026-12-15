"""Add the artist life timeline as the last slide of a Studio package (owner decision 2026-12-15, #99).

The slide (``src/artist_timeline.py``) goes on when every condition holds, otherwise the
package is built exactly as before:

* the topic names one artist and every work in the carousel, cover included, is theirs;
* the library's museum records agree on the artist's life dates, and every work falls in them;
* the carousel has room (Meta allows 10 items);
* the caption does not point at "the last slide" (that slide would no longer be the last);
* the slide renders with a clean slide QA (sizes, fonts, contrast, phone legibility).

``ARTFOLIO_TIMELINE_SLIDE=false`` turns it off without a code change.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.artist_timeline import ArtistTimeline, build_timeline, load_life_dates, render_timeline_slide
from src.carousel_policy import INSTAGRAM_API_MAX_CAROUSEL_ITEMS
from src.info_slides import MAX_INFO_ALT_CHARS, info_slide_name

TIMELINE_ENV = "ARTFOLIO_TIMELINE_SLIDE"
KIND = "artist_timeline"
LAST_SLIDE_RE = re.compile(r"\b(?:last|final|closing)\s+slide\b", re.IGNORECASE)
DEFAULT_KNOWLEDGE_DB = (Path(__file__).resolve().parents[2] / "data" / "knowledge_engine_v1_4_1"
                        / "artfolio_knowledge_v1_4_1.sqlite3")

logger = logging.getLogger(__name__)


def timeline_enabled(environ: Mapping[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(TIMELINE_ENV, "")
    return value.strip().lower() != "false"


def caption_points_at_last_slide(caption: object) -> bool:
    return bool(LAST_SLIDE_RE.search(str(caption or "")))


def timeline_alt_text(timeline: ArtistTimeline) -> str:
    life = timeline.life
    rows = "; ".join(f"{e.label}, {e.title}" for e in timeline.events)
    text = (f"A timeline of {timeline.artist}'s life, from birth in {life.birth} to death in {life.death}, "
            f"marking the years of the works in this post: {rows}.")
    if len(text) > MAX_INFO_ALT_CHARS:
        text = text[: MAX_INFO_ALT_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ;,") + "."
    return text


def plan_timeline(
    *,
    topic: Mapping[str, Any] | None,
    cover_artwork: Mapping[str, Any] | None,
    artworks: Sequence[Mapping[str, Any]],
    slide_count: int,
    caption: str,
    db_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[ArtistTimeline | None, str]:
    """The timeline to add, or None and the reason it is left out."""
    if not timeline_enabled(environ):
        return None, "flag_off"
    criteria = (topic or {}).get("selection_criteria") if isinstance(topic, Mapping) else None
    artist = str((criteria or {}).get("artist") or "").strip() if isinstance(criteria, Mapping) else ""
    if not artist:
        return None, "not_single_artist_topic"
    if slide_count >= INSTAGRAM_API_MAX_CAROUSEL_ITEMS:
        return None, "carousel_full"
    if caption_points_at_last_slide(caption):
        return None, "caption_mentions_last_slide"
    db = Path(db_path or DEFAULT_KNOWLEDGE_DB)
    if not db.is_file():
        return None, "knowledge_db_missing"
    works = [w for w in [cover_artwork, *artworks] if isinstance(w, Mapping)]
    try:
        timeline = build_timeline(artist, works, load_life_dates(artist, db))
    except Exception as error:  # a broken lookup leaves the package as it was
        logger.warning("timeline_slide_lookup_failed error=%s: %s", type(error).__name__, error)
        return None, "lookup_failed"
    return (timeline, "ok") if timeline is not None else (None, "no_agreeing_life_dates_or_work_outside")


def append_timeline_slide(
    slide_names: list[str],
    target_dir: Path,
    *,
    topic: Mapping[str, Any] | None,
    cover_artwork: Mapping[str, Any] | None,
    artworks: Sequence[Mapping[str, Any]],
    caption: str,
    db_path: Path | None = None,
    renderer: Any = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Render and append the timeline when it qualifies; returns the record for the manifest.

    ``{"added": True, "slide", "kind", "alt_text", ...}`` when the slide was added (``slide_names``
    gains its name), else ``{"added": False, "reason": ...}``. Never raises.
    """
    timeline, reason = plan_timeline(topic=topic, cover_artwork=cover_artwork, artworks=artworks,
                                     slide_count=len(slide_names), caption=caption, db_path=db_path,
                                     environ=environ)
    if timeline is None:
        return {"added": False, "reason": reason}
    name = info_slide_name(len(slide_names) + 1, KIND)
    try:
        if renderer is None:
            from src.studio.editorial_inner import _open_renderer

            with _open_renderer(Path(target_dir) / ".timeline_cache") as own:
                probe = render_timeline_slide(timeline, Path(target_dir) / name, renderer=own)
        else:
            probe = render_timeline_slide(timeline, Path(target_dir) / name, renderer=renderer)
    except Exception as error:
        logger.warning("timeline_slide_render_failed error=%s: %s", type(error).__name__, error)
        (Path(target_dir) / name).unlink(missing_ok=True)
        return {"added": False, "reason": f"render_error:{type(error).__name__}"}
    issues = list(probe.get("qa_issues") or [])
    if issues:
        (Path(target_dir) / name).unlink(missing_ok=True)
        return {"added": False, "reason": "qa_failed", "qa_issues": issues}
    slide_names.append(name)
    return {
        "added": True, "slide": name, "kind": KIND, "alt_text": timeline_alt_text(timeline),
        "artist": timeline.artist, "life": {"birth": timeline.life.birth, "death": timeline.life.death,
                                            "sources": list(timeline.life.sources)},
        "events": [{"year": e.year, "label": e.label, "title": e.title} for e in timeline.events],
    }


def manifest_info_slides(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The manifest's ``info_slides`` list for an ``append_timeline_slide`` record."""
    if not record.get("added"):
        return []
    return [{"slide": record["slide"], "kind": record["kind"], "alt_text": record["alt_text"],
             "artist": record.get("artist"), "life": record.get("life"), "events": record.get("events")}]
