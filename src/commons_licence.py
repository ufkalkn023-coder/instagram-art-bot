"""Licence of the Commons file behind a Wikidata painting (shared rules: ``artwork-licence-check`` skill).

Wikidata rows used to be marked ``PDM-1.0`` because the painter died in or before 1950. That date says
nothing about the reproduction, and Wikidata carries no image licence: ``P18`` only names a Commons file.
The licence is what that file page states in ``imageinfo.extmetadata`` (``License``, ``LicenseShortName``,
``LicenseUrl``), read through the MediaWiki API, 50 files per request.

Verdicts follow the shared rule set (``~/.agents/skills/artwork-licence-check/references/source-rules.md``):

* ok: CC0 or a public-domain mark. Publishable by the bots.
* credit: CC BY. Needs a credit line; the bots never publish it (owner rule), so the row leaves publish_ready.
* no: NC, ND, SA, GFDL and other copyleft, in copyright, unknown, a public-domain tag contradicted by
  ``Copyrighted=True``, or a never-source institution (V&A, Mauritshuis, Harvard Art Museums,
  Tokyo National Museum) named in the holding collection or the file's credit.
* missing: the file does not exist on Commons.

What a verdict does to a library row (``apply_to_row``):

* ok: ``image_license`` becomes the stated licence (``CC0-1.0`` or ``PDM-1.0``); the tier stays.
* credit: ``rights_state='attribution_required'``; publish_ready goes back to research_only.
* no: ``rights_state='licence_not_open'``; the row moves to ``licence_excluded`` (final, any tier).
* missing: ``rights_state='licence_unconfirmed'``; publish_ready / research_only move to ``broken_image``.

Every check is kept in ``commons_licence_check`` with the previous values, so a correction can be reversed.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import unquote, urlparse

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# Polite and descriptive, without personal details (Wikimedia User-Agent policy asks for a descriptive agent).
USER_AGENT = "ArtfolioLibraryBot/1.0 (open-access licence verification; batched MediaWiki API reads)"
BATCH = 50  # MediaWiki's title limit per request for clients without the bot right
EXTMETADATA_FIELDS = ("LicenseShortName", "License", "LicenseUrl", "UsageTerms", "AttributionRequired",
                      "Copyrighted", "Restrictions", "Artist", "Credit")
# Never-sources from the shared rule set, plus their web domains (a Commons Credit field often links the source).
NEVER_SOURCE_MARKERS = ("victoria and albert", "v&a", "vam.ac.uk", "mauritshuis", "harvard art museums",
                        "harvardartmuseums.org", "tokyo national museum", "tnm.jp")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS commons_licence_check (
    canonical_id TEXT PRIMARY KEY,
    file_title TEXT NOT NULL,
    verdict TEXT NOT NULL,              -- ok | credit | no | missing
    licence TEXT NOT NULL,              -- CC0-1.0 | PDM-1.0 | CC-BY-4.0 | CC-BY-SA-3.0 | ... | unknown
    evidence_json TEXT NOT NULL DEFAULT '{}',
    notes_json TEXT NOT NULL DEFAULT '[]',
    previous_archive_tier TEXT,
    previous_image_license TEXT,
    previous_rights_state TEXT,
    checked_at TEXT NOT NULL
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def commons_title(url: str) -> str | None:
    """``File:...`` title of a ``commons.wikimedia.org/wiki/Special:FilePath/<name>`` image URL."""
    parsed = urlparse(str(url or ""))
    marker = "/wiki/Special:FilePath/"
    if (parsed.hostname or "").lower() != "commons.wikimedia.org" or marker not in parsed.path:
        return None
    name = unquote(parsed.path.split(marker, 1)[1]).replace("_", " ").strip()
    return f"File:{name}" if name else None


# ----------------------------------------------------------------------------- classification

def classify_text(text: str) -> tuple[str, str]:
    """(verdict, licence family) for a licence id, URL or label; restrictions are checked first.

    Mirrors ``classify`` in the skill's ``scripts/check_licence.py`` so every Artfolio repo answers alike.
    """
    t = " " + re.sub(r"[_\s]+", " ", str(text or "").lower()) + " "
    if not t.strip():
        return "no", "unknown"
    if "no known copyright" in t:
        return "no", "no-known-copyright"
    if re.search(r"by-nc|cc by nc|noncommercial|non-commercial|-nc\b| nc ", t):
        return "no", "cc-by-nc"
    if re.search(r"by-nd|cc by nd|noderiv|-nd\b", t):
        return "no", "cc-by-nd"
    if re.search(r"by-sa|cc by sa|sharealike|share-alike", t):
        return "no", "cc-by-sa"
    if re.search(r"in copyright|all rights reserved|copyrighted|\binc\b|restricted|not public domain", t):
        return "no", "in-copyright"
    if re.search(r"publicdomain/zero|\bcc-?0\b|cc0|creative commons zero", t):
        return "ok", "CC0-1.0"
    if re.search(r"publicdomain/mark|\bpdm\b|public domain", t) or t.strip() in {"pd", "public-domain"}:
        return "ok", "PDM-1.0"
    if re.search(r"licenses/by/|\bcc-?by\b|cc by \d|attribution \d", t):
        return "credit", "cc-by"
    return "no", "unknown"


def _clean(value: Any) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).strip()


def _licence_name(code: str, family: str) -> str:
    """Stored licence name: the file's own code with its version (``cc-by-sa-3.0-de`` -> ``CC-BY-SA-3.0-DE``)."""
    if family in ("CC0-1.0", "PDM-1.0"):
        return family
    code = re.sub(r"\s+", "-", code.strip())
    return code.upper() if code else family


@dataclass(frozen=True)
class FileLicence:
    verdict: str                  # ok | credit | no | missing
    licence: str                  # CC0-1.0 | PDM-1.0 | CC-BY-4.0 | ... | unknown
    evidence: Mapping[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    @property
    def publishable(self) -> bool:
        return self.verdict == "ok"


MISSING = FileLicence("missing", "unknown", {}, ("file not found on Commons",))


def file_licence(info: Mapping[str, Any] | None, *, museum_name: str = "") -> FileLicence:
    """Verdict for one Commons ``imageinfo`` entry (``None``: the file does not exist)."""
    if not info:
        return MISSING
    raw = info.get("extmetadata") or {}
    meta = {k: _clean((raw.get(k) or {}).get("value")) for k in EXTMETADATA_FIELDS}
    evidence = {k: v for k, v in meta.items() if v}
    notes: list[str] = []
    verdict, family = classify_text(" ".join(filter(None, (meta["License"], meta["LicenseShortName"],
                                                            meta["LicenseUrl"]))))
    licence = _licence_name(meta["License"], family)
    # CC0 is a waiver by a rights holder, so Commons reports Copyrighted=True for every CC0 file (all Met Open
    # Access uploads, checked 2026-12-18). Only a public-domain mark is contradicted by that flag.
    if verdict == "ok" and licence == "PDM-1.0" and meta["Copyrighted"].lower() == "true":
        verdict, licence = "no", "contradictory"
        notes.append("Copyrighted=True contradicts the public-domain tag")
    if meta["Restrictions"]:
        notes.append(f"restrictions:{meta['Restrictions']}")
    haystack = " ".join([museum_name, meta["Credit"], meta["Artist"]]).lower()
    hit = next((m for m in NEVER_SOURCE_MARKERS if m in haystack), None)
    if hit:
        verdict = "no"
        notes.append(f"never_source:{hit}")
    return FileLicence(verdict, licence, evidence, tuple(notes))


def licence_rights(fl: FileLicence) -> dict[str, str]:
    """``rights_state`` / ``work_copyright_status`` / ``image_license`` for a newly collected row."""
    if fl.verdict == "ok":
        return {"rights_state": "verified_open_usable", "work_copyright_status": "public_domain",
                "image_license": fl.licence}
    state = {"credit": "attribution_required", "no": "licence_not_open"}.get(fl.verdict, "licence_unconfirmed")
    return {"rights_state": state, "work_copyright_status": "unknown", "image_license": fl.licence}


# ----------------------------------------------------------------------------- MediaWiki API

def imageinfo_params(titles: Sequence[str], *, size: bool = False) -> dict[str, str]:
    """Query parameters asking for the licence fields (and optionally size and MIME type) of ``titles``."""
    iiprop = "extmetadata|size|mime" if size else "extmetadata"
    return {"action": "query", "format": "json", "formatversion": "2", "prop": "imageinfo", "iiprop": iiprop,
            "iiextmetadatafilter": "|".join(EXTMETADATA_FIELDS), "iiextmetadatalanguage": "en",
            "redirects": "1", "maxlag": "5", "titles": "|".join(titles)}


def parse_imageinfo(payload: Mapping[str, Any], titles: Sequence[str]) -> dict[str, dict[str, Any] | None]:
    """title -> its ``imageinfo`` entry, following normalized titles and redirects; ``None`` when missing."""
    query = (payload or {}).get("query") or {}
    alias = {m["from"]: m["to"] for m in [*(query.get("normalized") or []), *(query.get("redirects") or [])]}
    pages = {p.get("title"): p for p in query.get("pages") or []}
    out: dict[str, dict[str, Any] | None] = {}
    for title in titles:
        name = title
        for _ in range(3):
            name = alias.get(name, name)
        page = pages.get(name) or {}
        info = (page.get("imageinfo") or [None])[0]
        out[title] = None if page.get("missing") or not info else info
    return out


# ----------------------------------------------------------------------------- library rows

def demoted_tier(tier: str, verdict: str) -> str:
    """The archive tier a row moves to after a check (see the module docstring)."""
    if verdict == "no":
        return "licence_excluded"
    if verdict == "credit" and tier == "publish_ready":
        return "research_only"
    if verdict == "missing" and tier in ("publish_ready", "research_only"):
        return "broken_image"
    return tier


def apply_to_row(conn: sqlite3.Connection, canonical_id: str, file_title: str, fl: FileLicence) -> str:
    """Record the check and change the row as the module docstring says. Returns the tier change made
    (``kept``, ``publish_ready->research_only``, ...). The caller owns the transaction."""
    ensure_schema(conn)
    prev = conn.execute("SELECT archive_tier, image_license, rights_state FROM normalized_artworks "
                        "WHERE canonical_id = ?", (canonical_id,)).fetchone()
    if prev is None:
        return "row_missing"
    tier, licence, rights = prev
    # A re-check keeps the values from before the first one, so the correction stays reversible.
    first = conn.execute("SELECT previous_archive_tier, previous_image_license, previous_rights_state "
                         "FROM commons_licence_check WHERE canonical_id = ?", (canonical_id,)).fetchone()
    conn.execute(
        "INSERT OR REPLACE INTO commons_licence_check (canonical_id, file_title, verdict, licence, evidence_json, "
        "notes_json, previous_archive_tier, previous_image_license, previous_rights_state, checked_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (canonical_id, file_title, fl.verdict, fl.licence, json.dumps(dict(fl.evidence), ensure_ascii=False),
         json.dumps(list(fl.notes), ensure_ascii=False), *(first or prev), utc_now()))
    new_tier = tier
    if fl.verdict == "ok":
        conn.execute("UPDATE normalized_artworks SET image_license = ?, rights_state = 'verified_open_usable' "
                     "WHERE canonical_id = ?", (fl.licence, canonical_id))
    else:
        new_tier = demoted_tier(tier, fl.verdict)
        conn.execute("UPDATE normalized_artworks SET image_license = ?, rights_state = ?, archive_tier = ? "
                     "WHERE canonical_id = ?",
                     (fl.licence, licence_rights(fl)["rights_state"], new_tier, canonical_id))
    return "kept" if new_tier == tier else f"{tier}->{new_tier}"
