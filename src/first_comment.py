"""First comment with the museum sources of a published carousel (owner decision 2026-12-15, #177).

Off by default: ``ARTFOLIO_FIRST_COMMENT=true`` turns it on. After a confirmed carousel
publication the account comments once on its own post with each work's museum record page,
in slide order, so the caption stays short and the sources are one tap away.

The comment never touches the publication: it runs after the queue claim is finished, a
failure is only logged and recorded, and the POST is never retried (a timed-out comment may
have been created, and a duplicate comment is worse than none). Meta requires the
``instagram_manage_comments`` permission on the token (docs/INSTAGRAM_TOKEN_REFRESH.md).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from src.artwork_metadata import display_museum_text

FIRST_COMMENT_ENV = "ARTFOLIO_FIRST_COMMENT"
COMMENT_LIMIT = 2200  # Instagram's comment length limit, the same as a caption
HEADER = "Sources, in slide order:"
FOOTER = "Images: public domain, from the museums' open access collections."
_SCHEME = re.compile(r"^https?://(?:www\.)?", re.IGNORECASE)
_MENTION_OR_TAG = re.compile(r"[@#]")

logger = logging.getLogger(__name__)


def first_comment_enabled(environ: Mapping[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(FIRST_COMMENT_ENV, "")
    return value.strip().lower() == "true"


def _clean(value: object) -> str:
    # A stray @ or # in a museum title would turn into a mention or a hashtag.
    return _MENTION_OR_TAG.sub("", display_museum_text(value)).replace("—", ", ").strip()


def _source_line(label: str, art: Mapping[str, Any]) -> str | None:
    url = str(art.get("artwork_url") or art.get("source_url") or "").strip()
    title = _clean(art.get("title"))
    museum = _clean(art.get("museum") or art.get("museum_name"))
    if not url or not title or not museum:
        return None
    return f"{label} {title}, {museum}: {_SCHEME.sub('', url).rstrip('/')}"


def build_first_comment(artworks: Sequence[Mapping[str, Any]], *, composite_cover: bool = False) -> str | None:
    """The source comment for a carousel, or None when no work has a record page.

    ``artworks`` is the publication order: without a composite cover the first work is the
    cover and the rest are numbered like the caption's credit lines.
    """
    lines: list[str] = []
    for index, art in enumerate(artworks):
        if composite_cover:
            label = f"{index + 1}."
        else:
            label = "Cover:" if index == 0 else f"{index}."
        line = _source_line(label, art)
        if line:
            lines.append(line)
    if not lines:
        return None
    text = "\n".join([HEADER, *lines, "", FOOTER])
    while len(text) > COMMENT_LIMIT and len(lines) > 1:
        lines.pop()
        text = "\n".join([HEADER, *lines, "", FOOTER])
    return text if len(text) <= COMMENT_LIMIT else None


def post_first_comment(
    media_id: str,
    artworks: Sequence[Mapping[str, Any]],
    *,
    composite_cover: bool = False,
    access_token: str | None,
    environ: Mapping[str, str] | None = None,
    post: Callable[[str, str, str], str] | None = None,
) -> dict[str, Any]:
    """Comment once on a published carousel; returns a record for the archive. Never raises."""
    if not first_comment_enabled(environ):
        return {"status": "off"}
    message = build_first_comment(artworks, composite_cover=composite_cover)
    if message is None:
        return {"status": "skipped", "reason": "no_source_pages"}
    if not media_id or not access_token:
        return {"status": "skipped", "reason": "missing_media_or_token"}
    if post is None:
        from src.instagram_poster import post_comment as post
    try:
        comment_id = post(media_id, message, access_token)
    except Exception as error:  # the publication is already confirmed; only record the miss
        logger.warning("first_comment_failed media_id=%s error=%s: %s", media_id, type(error).__name__, error)
        return {"status": "failed", "error": f"{type(error).__name__}: {str(error)[:200]}"}
    logger.info("first_comment_posted media_id=%s comment_id=%s", media_id, comment_id)
    return {"status": "posted", "comment_id": comment_id, "lines": message.count("\n") - 2}
