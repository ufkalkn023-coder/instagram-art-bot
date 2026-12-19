"""Reusable local Feed content, independent of publication authorization/state."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
import hashlib
import json
import re


@dataclass(frozen=True)
class PreparedFeedContent:
    publication_format: Literal["single", "carousel"]
    artworks: tuple[dict[str, Any], ...]
    media_paths: tuple[str, ...]
    caption: str
    alt_text: str | None = None
    publication_metadata: dict[str, Any] = field(default_factory=dict)
    theme_id: str | None = None
    theme_family: str | None = None
    carousel_format: str | None = None
    # Slides that show no artwork (src/info_slides.py): {"index", "kind", "alt_text"}.
    info_slides: tuple[dict[str, Any], ...] = ()

    def __post_init__(self) -> None:
        from src.carousel_policy import INSTAGRAM_API_MAX_CAROUSEL_ITEMS
        from src.info_slides import validate_info_slides

        count = len(self.artworks)
        media_count = len(self.media_paths)
        if self.info_slides and self.publication_format != "carousel":
            raise ValueError("Only a carousel can carry info slides")
        object.__setattr__(self, "info_slides", validate_info_slides(self.info_slides, media_count))
        art_media = media_count - len(self.info_slides)
        if self.publication_format == "single":
            valid = count == 1 and media_count == 1
        elif self.publication_format == "carousel":
            # Legacy distinct-cover carousels carry N+1 artworks for N+1 artwork slides (4..10).
            # Composite-cover carousels carry N artworks (3..9) with N+1 artwork slides.
            # Info slides come on top; the whole carousel stays within Meta's 10 items.
            valid = media_count <= INSTAGRAM_API_MAX_CAROUSEL_ITEMS and (
                (4 <= count <= INSTAGRAM_API_MAX_CAROUSEL_ITEMS and art_media == count)
                or (3 <= count <= INSTAGRAM_API_MAX_CAROUSEL_ITEMS - 1 and art_media == count + 1)
            )
        else:
            valid = False
        if not valid:
            raise ValueError("Prepared content must match the Feed format cardinality")
        if not isinstance(self.caption, str) or not self.caption.strip() or len(self.caption) > 2200:
            raise ValueError("Prepared Feed caption is empty or too long")

    @property
    def is_composite_cover(self) -> bool:
        return (
            self.publication_format == "carousel"
            and len(self.media_paths) - len(self.info_slides) == len(self.artworks) + 1
        )

    def slide_alt_texts(self) -> tuple[str | None, ...]:
        """One accessibility description per slide, aligned with ``media_paths``.

        A composite cover is made from several works, so it gets the package alt text;
        every other slide shows one artwork and gets that artwork's own description, and an
        info slide (no artwork) gets its own stored description.
        """
        artwork_texts = [artwork_alt_text(artwork) for artwork in self.artworks]
        cover = self.alt_text or cover_alt_text(self.caption, self.artworks)
        texts: list[str | None] = [cover, *artwork_texts] if self.is_composite_cover else artwork_texts
        for entry in self.info_slides:  # sorted by position, so earlier inserts keep later ones right
            texts.insert(entry["index"], entry["alt_text"])
        return tuple(texts)

    @property
    def cover_artwork(self) -> dict[str, Any] | None:
        """The work on a composite cover. Packages queued before 2026-12-19 do not name it."""
        cover = (self.publication_metadata or {}).get("cover_artwork")
        return cover if isinstance(cover, dict) and cover.get("id") else None

    @property
    def publication_ids(self) -> tuple[str, ...]:
        return tuple(art["id"] for art in self.artworks)

    @property
    def featured_ids(self) -> tuple[str, ...]:
        if self.is_composite_cover:
            return self.publication_ids
        return self.publication_ids[1:]


# Meta's alt_text limit is 1000 characters (src/instagram_poster.py trims to it as well).
COVER_ALT_MAX_CHARS = 1000


def cover_alt_text(caption: str, artworks: Sequence[dict]) -> str | None:
    """Alt text for a composite cover that has none stored (owner decision 2026-12-18).

    No queued package carried a cover description, so the cover, the slide Instagram search
    and screen readers meet first, went out without one. This repeats the caption's first
    sentence, which names the topic, and the works the slides show: both are words people
    search for.
    """
    works = []
    for artwork in artworks:
        title = str(artwork.get("title") or "").strip()
        artist = str(artwork.get("artist") or "").strip()
        if title:
            works.append(f"'{title}'" + (f" by {artist}" if artist else ""))
    if not works:
        return None
    first_line = str(caption or "").strip().split("\n", 1)[0]
    match = re.search(r"(?<!\b\w)[.!?](?=\s|$)", first_line)
    hook = (first_line[:match.end()] if match else first_line).strip()
    text = (f"{hook} " if hook else "") + "Cover slide of an art history carousel; the slides show " + "; ".join(works) + "."
    return text if len(text) <= COVER_ALT_MAX_CHARS else text[:COVER_ALT_MAX_CHARS - 1].rsplit(" ", 1)[0] + "…"


def artwork_alt_text(artwork: dict) -> str | None:
    """Prefer the stored alt text; otherwise build a factual line from the plaque fields."""
    stored = artwork.get("alt_text")
    if isinstance(stored, str) and stored.strip():
        return stored.strip()
    title = str(artwork.get("title") or "").strip()
    if not title:
        return None
    parts = [f"'{title}'"]
    artist = str(artwork.get("artist") or "").strip()
    if artist:
        parts.append(f"by {artist}")
    date = str(artwork.get("date") or artwork.get("year") or "").strip()
    text = " ".join(parts) + (f", {date}" if date else "")
    museum = str(artwork.get("museum") or "").strip()
    if museum:
        text += f", {museum}"
    return text + "."


def artwork_digest(artwork: dict) -> str:
    return hashlib.sha256(json.dumps(artwork, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()
