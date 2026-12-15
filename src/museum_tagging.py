"""Museum location tag and collection mention on Feed carousels (owner brief 2026-12-15, job 2).

Off by default (PREF-011): ``ARTFOLIO_MUSEUM_TAGGING=true`` turns it on. When on, a carousel
gets the holding museum's Facebook location Page (``location_id`` on the CAROUSEL parent
container, which Graph API v27.0 documents; children do not take it) and its caption ends
with ``Collection: @handle``. Only rows marked ``verified`` in ``data/museum_accounts.json``
are used. A missing, unverified or malformed match leaves the post as it is: tagging never
blocks or delays a publication.

``user_tags`` is not used: v27.0 lists it for image, reel and story containers and carousel
image children (with x/y coordinates), not for the CAROUSEL parent.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MUSEUM_TAGGING_ENV = "ARTFOLIO_MUSEUM_TAGGING"
DEFAULT_ACCOUNTS_PATH = Path(__file__).resolve().parents[1] / "data" / "museum_accounts.json"
MAX_MENTIONS = 3
INSTAGRAM_CAPTION_LIMIT = 2200
_HANDLE = re.compile(r"[A-Za-z0-9._]{1,30}")
_LOCATION_ID = re.compile(r"\d{5,25}")

logger = logging.getLogger(__name__)


def museum_tagging_enabled(environ: Mapping[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(MUSEUM_TAGGING_ENV, "")
    return value.strip().lower() == "true"


def normalize_museum(name: object) -> str:
    text = " ".join(str(name or "").split()).casefold()
    return text[4:] if text.startswith("the ") else text


@dataclass(frozen=True)
class MuseumAccount:
    names: tuple[str, ...]
    instagram: str | None
    location_id: str | None


class MuseumAccounts:
    """Verified rows only; anything else in the file is ignored here."""

    def __init__(self, accounts: Sequence[MuseumAccount]):
        self._by_name: dict[str, MuseumAccount] = {}
        for account in accounts:
            for name in account.names:
                self._by_name[normalize_museum(name)] = account

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "MuseumAccounts":
        accounts = []
        for row in document.get("museums") or ():
            if not isinstance(row, Mapping) or row.get("status") != "verified":
                continue
            handle = row.get("instagram")
            location = row.get("location_id")
            accounts.append(MuseumAccount(
                names=tuple(str(n) for n in row.get("names") or () if str(n).strip()),
                instagram=handle if isinstance(handle, str) and _HANDLE.fullmatch(handle) else None,
                location_id=str(location) if location is not None and _LOCATION_ID.fullmatch(str(location)) else None,
            ))
        return cls(accounts)

    @classmethod
    def load(cls, path: Path = DEFAULT_ACCOUNTS_PATH) -> "MuseumAccounts":
        return cls.from_document(json.loads(Path(path).read_text(encoding="utf-8")))

    def lookup(self, museum: object) -> MuseumAccount | None:
        return self._by_name.get(normalize_museum(museum))


@dataclass(frozen=True)
class TaggingPlan:
    caption: str
    location_id: str | None = None
    location_museum: str | None = None
    mentions: tuple[str, ...] = ()
    caption_line: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {"location_id": self.location_id, "location_museum": self.location_museum,
                "mentions": list(self.mentions), "caption_line": self.caption_line, "notes": list(self.notes)}


def _museum_of(artwork: Mapping[str, Any]) -> str:
    return str(artwork.get("museum") or artwork.get("museum_name") or "").strip()


def plan_tagging(caption: str, artworks: Sequence[Mapping[str, Any]], accounts: MuseumAccounts, *,
                 max_caption_chars: int = INSTAGRAM_CAPTION_LIMIT) -> TaggingPlan:
    """Location and mention line for one carousel; the caption is unchanged when nothing fits."""
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    by_handle: dict[str, tuple[MuseumAccount, str]] = {}
    location_candidates: dict[str, tuple[MuseumAccount, str]] = {}
    unmatched: list[str] = []
    for index, artwork in enumerate(artworks):
        museum = _museum_of(artwork)
        account = accounts.lookup(museum) if museum else None
        if account is None:
            if museum and museum not in unmatched:
                unmatched.append(museum)
            continue
        key = account.instagram or f"location:{account.location_id}"
        counts[key] = counts.get(key, 0) + 1
        first_seen.setdefault(key, index)
        if account.instagram:
            by_handle[account.instagram] = (account, museum)
        if account.location_id:
            location_candidates[key] = (account, museum)
    rank = sorted(counts, key=lambda key: (-counts[key], first_seen[key]))
    notes = [f"no verified account: {name}" for name in unmatched]

    location_id = location_museum = None
    for key in rank:
        if key in location_candidates:
            account, location_museum = location_candidates[key]
            location_id = account.location_id
            break

    already = caption.casefold()
    mentions = tuple(handle for handle in rank if handle in by_handle
                     and f"@{handle.casefold()}" not in already)[:MAX_MENTIONS]
    line = None
    new_caption = caption
    if mentions:
        label = "Collection" if len(mentions) == 1 else "Collections"
        line = f"{label}: " + ", ".join(f"@{handle}" for handle in mentions)
        candidate = f"{caption.rstrip()}\n\n{line}"
        if len(candidate) <= max_caption_chars:
            new_caption = candidate
        else:
            notes.append("caption line skipped: caption limit")
            line, mentions = None, ()
    return TaggingPlan(caption=new_caption, location_id=location_id, location_museum=location_museum,
                       mentions=mentions, caption_line=line, notes=tuple(notes))


def tagging_for_publication(caption: str, artworks: Sequence[Mapping[str, Any]], *,
                            environ: Mapping[str, str] | None = None,
                            accounts_path: Path = DEFAULT_ACCOUNTS_PATH) -> TaggingPlan:
    """What the publisher sends. Flag off, or any error: the caption as it is, no location."""
    if not museum_tagging_enabled(environ):
        return TaggingPlan(caption=caption)
    try:
        plan = plan_tagging(caption, artworks, MuseumAccounts.load(accounts_path))
    except Exception as error:  # noqa: BLE001 - tagging must never block a publication
        logger.warning("museum_tagging_skipped reason=%s", type(error).__name__)
        return TaggingPlan(caption=caption, notes=(f"skipped: {type(error).__name__}",))
    logger.info("museum_tagging location=%s mentions=%s", bool(plan.location_id), ",".join(plan.mentions) or "-")
    return plan
