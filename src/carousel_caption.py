"""Deterministic formatting for carousel captions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from src.artwork_metadata import display_artist_name, display_medium, display_title

if TYPE_CHECKING:
    from src.carousel_copy import CarouselCopyBundle

MAX_CAPTION_CHARS = 2200


def _clean_credit_field(value: object, fallback: str = "") -> str:
    if value is None:
        return fallback
    text = " ".join(str(value).replace("\u2014", "-").split())
    return text if text else fallback


def format_ordered_museum_credits(artworks: Sequence[Mapping[str, object]]) -> str:
    """Format ordered full museum credits: '1. Artist, Title, Year, Medium, Museum'."""
    entries: list[str] = []
    for index, artwork in enumerate(artworks, start=1):
        artist = _clean_credit_field(display_artist_name(artwork.get("artist")), "Artist unknown")
        title = _clean_credit_field(display_title(artwork.get("title")), "Untitled work")
        year = _clean_credit_field(artwork.get("year") or artwork.get("date"), "")
        medium = _clean_credit_field(display_medium(artwork.get("medium")), "")
        museum = _clean_credit_field(
            artwork.get("museum") or artwork.get("source"), "Museum unknown"
        )
        parts = [artist, title]
        if year:
            parts.append(year)
        if medium:
            parts.append(medium)
        parts.append(museum)
        entries.append(f"{index}. {', '.join(parts)}")
    return "\n".join(entries)


def format_cover_credit(cover_artwork: Mapping[str, object]) -> str:
    """Format the structured single-line cover credit preserving museum attribution."""
    credit = format_ordered_museum_credits([cover_artwork]).removeprefix("1. ").strip()
    return f"Cover: {credit}" if credit else ""


def format_carousel_caption_raw(
    bundle: CarouselCopyBundle,
    artworks: Sequence[Mapping[str, object]],
) -> str:
    """Assemble the untruncated caption-first narrative and ordered full credits."""
    sections: list[str] = []
    hook = " ".join(bundle.opening_hook.split())
    narrative = " ".join(bundle.narrative_paragraph.split())
    credits = format_ordered_museum_credits(artworks)
    if hook:
        sections.append(hook)
    if narrative:
        sections.append(narrative)
    if credits:
        sections.append(credits)
    if bundle.closing_question:
        question = " ".join(bundle.closing_question.split())
        if question:
            sections.append(question)
    if bundle.hashtags:
        tags = " ".join(tag.strip() for tag in bundle.hashtags if tag.strip())
        if tags:
            sections.append(tags)
    return "\n\n".join(sections)


def _trim_to_word_boundary(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    cut = text[: max_len - 3].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip(",;:-")
    return f"{cut}..."


def _format_bundle_caption(
    bundle: CarouselCopyBundle,
    artworks: Sequence[Mapping[str, object]],
) -> str:
    raw = format_carousel_caption_raw(bundle, artworks)
    if len(raw) <= MAX_CAPTION_CHARS:
        return raw

    hook = " ".join(bundle.opening_hook.split())
    narrative = " ".join(bundle.narrative_paragraph.split())
    credits = format_ordered_museum_credits(artworks)
    question = " ".join(bundle.closing_question.split()) if bundle.closing_question else ""
    tags = " ".join(tag.strip() for tag in bundle.hashtags if tag.strip())

    fixed_sections = [s for s in (hook, credits, question, tags) if s]
    fixed_len = sum(len(s) for s in fixed_sections) + 2 * len(fixed_sections)
    available_for_narrative = MAX_CAPTION_CHARS - fixed_len

    if narrative and available_for_narrative >= 20:
        trimmed_narrative = _trim_to_word_boundary(narrative, available_for_narrative)
        sections = [s for s in (hook, trimmed_narrative, credits, question, tags) if s]
        candidate = "\n\n".join(sections)
        if len(candidate) <= MAX_CAPTION_CHARS:
            return candidate

    # Drop narrative if fixed credits + hook + tags leave no room, then hard-bound.
    fallback = "\n\n".join(fixed_sections)
    if len(fallback) <= MAX_CAPTION_CHARS:
        return fallback
    return _trim_to_word_boundary(fallback, MAX_CAPTION_CHARS)


def format_featured_works(artworks: Sequence[Mapping[str, object]]) -> str:
    """Format only the selected carousel artworks, preserving source metadata."""
    entries = []
    for index, artwork in enumerate(artworks, start=1):
        entries.append(
            f"{index}. {artwork['title']}, {display_artist_name(artwork['artist'])}, {artwork['date']}\n"
            f"   {artwork['museum']}"
        )
    return "\n".join(entries)


def format_carousel_caption(
    bundle: CarouselCopyBundle | None = None,
    artworks: Sequence[Mapping[str, object]] | None = None,
    *,
    theme_title: str | None = None,
    editorial_intro: str | None = None,
    hashtags: str | None = None,
    featured_artworks: Sequence[Mapping[str, object]] | None = None,
    cover_artwork: Mapping[str, object] | None = None,
) -> str:
    """Format a carousel caption from a CarouselCopyBundle or legacy keyword fields."""
    if bundle is not None:
        if artworks is None:
            raise TypeError("artworks is required when formatting a CarouselCopyBundle")
        return _format_bundle_caption(bundle, artworks)

    if (
        theme_title is None
        or editorial_intro is None
        or hashtags is None
        or featured_artworks is None
    ):
        raise TypeError(
            "Provide either (bundle, artworks) or legacy keyword arguments "
            "(theme_title, editorial_intro, hashtags, featured_artworks)"
        )

    featured_works = format_featured_works(featured_artworks)
    cover_credit = ""
    if cover_artwork is not None:
        cover_id = cover_artwork.get("id")
        if cover_id is None or not any(item.get("id") == cover_id for item in featured_artworks):

            def metadata(name: str, fallback: str) -> str:
                value = cover_artwork.get(name)
                return str(value).strip() if value is not None and str(value).strip() else fallback

            title = metadata("title", "Untitled work")
            artist = metadata("artist", "Artist unknown")
            date = metadata("date", "")
            museum = metadata("museum", metadata("source", "Source unknown"))
            date_credit = f", {date}" if date else ""
            cover_credit = f"Cover Artwork\n\n{title}, {artist}{date_credit}\n{museum}\n\n"
    return (
        f"{theme_title}\n\n"
        f"{editorial_intro}\n\n"
        f"{cover_credit}"
        f"Featured Works\n\n"
        f"{featured_works}\n\n"
        f"{hashtags}"
    )
