"""Read-only research context for one carousel, built from the existing knowledge engine.

This is not a new research engine and it stores nothing. It reads what already exists:

* the selected artwork dicts (raw museum record fields, plus the trusted enrichment the
  curatorial selector merged in through ``artwork_enrichment.merge_into_record``), and
* ``artwork_facts`` / ``normalized_artworks`` in the knowledge engine SQLite (the single
  owner of sourced art-history facts), for per-fact source references.

It returns a plain dict that the headline editor, the caption builder and the Studio
package audit can read. Every item carries an ``origin`` so readers can keep museum data,
sourced facts, editorial decisions and inferences apart:

* ``museum_record``   raw fields from the holding museum's record
* ``sourced_fact``    a row in ``artwork_facts`` with a source and source_ref
* ``editorial``       a decision made by Artfolio (topic copy, selection reasons)
* ``inference``       derived by this module (shared motifs, date span); never a fact
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.artwork_enrichment import (
    QUOTABLE_PROSE_SOURCES,
    TRUSTED_STATUSES,
    has_enrichment,
    iconclass_short_label,
    is_curation_term,
)
from src.artwork_metadata import states_bce

SCHEMA_VERSION = "1.0"
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")
_ICON_FIELDS = ("iconclass", "depicts")
_TERM_FIELDS = ("subject", "theme", "genre", "keyword")
_STYLE_FIELDS = ("movement", "style", "school")
_SOURCE_FIELDS = (*_ICON_FIELDS, *_TERM_FIELDS, *_STYLE_FIELDS, "description")
_MAX_NOTE_CHARS = 320
_DEPARTMENT_RE = re.compile(
    r"\b(art|arts|painting|paintings|sculpture|prints|drawings|photographs|textiles|collection)\b$", re.I
)


def _text(value: object) -> str:
    return str(value or "").strip()


def _cid(art: Mapping[str, Any]) -> str:
    return _text(art.get("canonical_id") or art.get("id") or art.get("artwork_id"))


def _first_sentences(text: str, max_sentences: int = 2, max_chars: int = _MAX_NOTE_CHARS) -> str:
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(_text(text)) if p.strip()]
    out = ""
    for part in parts[:max_sentences]:
        candidate = f"{out} {part}".strip()
        if len(candidate) > max_chars:
            break
        out = candidate
    return out or _text(text)[:max_chars].rsplit(" ", 1)[0]


def _years(text: str) -> list[int]:
    return [] if states_bce(text) else [int(y) for y in _YEAR_RE.findall(text or "")]


def _load_fact_rows(conn: sqlite3.Connection, canonical_ids: Sequence[str]) -> dict[str, list[dict[str, str]]]:
    if not canonical_ids or not has_enrichment(conn):
        return {}
    ids = list(dict.fromkeys(c for c in canonical_ids if c))
    marks = ",".join("?" for _ in ids)
    fields = ",".join("?" for _ in _SOURCE_FIELDS)
    statuses = ",".join("?" for _ in TRUSTED_STATUSES)
    rows = conn.execute(
        "SELECT f.canonical_id, f.field, f.value, f.source, f.source_ref, f.derivation, v.label_en "
        "FROM artwork_facts f LEFT JOIN vocabulary_terms v "
        "ON f.field = 'iconclass' AND v.scheme = 'iconclass' AND v.term_id = f.value_id "
        f"WHERE f.canonical_id IN ({marks}) AND f.field IN ({fields}) "
        f"AND f.verification_status IN ({statuses}) AND f.confidence = 'high' "
        "ORDER BY f.canonical_id, f.field, f.source",
        [*ids, *_SOURCE_FIELDS, *TRUSTED_STATUSES],
    ).fetchall()
    out: dict[str, list[dict[str, str]]] = {}
    for cid, field, value, source, ref, derivation, icon_label in rows:
        if field == "iconclass":
            if not icon_label:
                continue
            value = iconclass_short_label(icon_label)
        out.setdefault(cid, []).append(
            {
                "field": field,
                "value": _text(value),
                "source": _text(source),
                "source_ref": _text(ref),
                "derivation": _text(derivation),
            }
        )
    return out


def _load_period_rows(conn: sqlite3.Connection, canonical_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    ids = list(dict.fromkeys(c for c in canonical_ids if c))
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    try:
        rows = conn.execute(
            "SELECT canonical_id, creation_date, century, movement_style, style_or_period, culture, "
            f"museum_record_url FROM normalized_artworks WHERE canonical_id IN ({marks})",
            ids,
        ).fetchall()
    except sqlite3.Error:
        return {}
    keys = ("creation_date", "century", "movement_style", "style_or_period", "culture", "museum_record_url")
    return {row[0]: dict(zip(keys, row[1:])) for row in rows}


def _artwork_context(
    art: Mapping[str, Any],
    slot: str,
    facts: list[dict[str, str]],
    period: Mapping[str, Any],
) -> dict[str, Any]:
    cid = _cid(art)
    record_url = _text(art.get("source_url") or art.get("artwork_url") or period.get("museum_record_url"))
    evidence = art.get("topic_evidence") or {}
    relevance = evidence.get("relevance") or {}

    curator_notes: list[dict[str, str]] = []
    secondary_description = ""
    restricted_notes = 0
    iconography: list[dict[str, str]] = []
    terms: list[dict[str, str]] = []
    styles: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for fact in facts:
        key = (fact["field"], fact["value"].lower())
        if key in seen:
            continue
        seen.add(key)
        if fact["field"] == "description":
            if fact["derivation"] != "official_museum":
                continue
            if fact["source"] not in QUOTABLE_PROSE_SOURCES:
                restricted_notes += 1
                continue
            curator_notes.append(
                {
                    "text": _first_sentences(fact["value"]),
                    "source": fact["source"],
                    "source_ref": fact["source_ref"] or record_url,
                    "origin": "sourced_fact",
                }
            )
            continue
        if not is_curation_term(fact["value"]):
            continue
        item = {
            "term": fact["value"],
            "field": fact["field"],
            "source": fact["source"],
            "source_ref": fact["source_ref"],
            "origin": "sourced_fact",
            "secondary": fact["derivation"] != "official_museum",
        }
        if fact["field"] in _ICON_FIELDS:
            iconography.append(item)
        elif fact["field"] in _STYLE_FIELDS:
            styles.append(item)
        else:
            terms.append(item)

    # Without a DB, fall back to what the selector already merged into the record.
    if not facts:
        desc = _text(art.get("description"))
        if desc and cid.startswith("wikidata_"):
            # A Wikidata description is a community summary, not a curator's note.
            secondary_description = _first_sentences(desc)
        elif desc:
            curator_notes.append(
                {"text": _first_sentences(desc), "source": _text(art.get("museum")), "source_ref": record_url,
                 "origin": "museum_record"}
            )
        for term in list(art.get("depicted_terms") or [])[:12]:
            iconography.append({"term": _text(term), "field": "depicts", "source": "record_enrichment",
                                "source_ref": "", "origin": "sourced_fact", "secondary": True})

    date_text = _text(art.get("year") or art.get("date") or period.get("creation_date"))
    movement = ""
    department = ""
    for value in (period.get("movement_style"), period.get("style_or_period"), art.get("style")):
        text = _text(value)
        if not text:
            continue
        if _DEPARTMENT_RE.search(text):
            department = department or text  # a collection department, not a movement or period
        elif not movement:
            movement = text
    uncertain: list[str] = []
    if not date_text:
        uncertain.append("date_missing")
    elif not _years(date_text):
        uncertain.append("date_not_numeric")
    elif re.search(r"(?<![a-z])(c\.|ca\.|circa|about|probably|possibly)(?![a-z])", date_text, re.I):
        uncertain.append("date_approximate")
    if not curator_notes:
        uncertain.append("no_quotable_curator_note")
    if secondary_description:
        uncertain.append("description_from_wikidata_only")
    if restricted_notes:
        uncertain.append("curator_note_not_quotable_license_unverified")
    if iconography and all(i["secondary"] for i in iconography):
        uncertain.append("iconography_secondary_source_only")
    if not _text(art.get("artist") or art.get("artist_name")) or _text(art.get("artist")).lower() in {"unknown", "anonymous"}:
        uncertain.append("artist_unattributed")

    return {
        "slot": slot,
        "canonical_id": cid,
        "title": _text(art.get("title")),
        "artist": _text(art.get("artist") or art.get("artist_name")),
        "date": date_text,
        "century": None if states_bce(date_text) else period.get("century"),  # the library counts CE centuries
        "movement_or_period": movement,
        "collection_department": department,
        "medium": _text(art.get("medium")),
        "museum": _text(art.get("museum") or art.get("museum_name")),
        "museum_record_url": record_url,
        "relation_to_topic": {
            "tier": art.get("curatorial_tier") or evidence.get("tier"),
            "matched_keywords": list(evidence.get("matched_keywords") or art.get("matched_keywords") or [])[:6],
            "reason_en": _text(relevance.get("reason_en") or evidence.get("justification_en")
                               or art.get("inclusion_reason_en")),
            "origin": "editorial",
        },
        "curator_notes": curator_notes[:2],
        "secondary_description": {"text": secondary_description, "origin": "secondary_record"} if secondary_description else None,
        "iconography": iconography[:10],
        "subject_terms": terms[:10],
        "style_terms": styles[:4],
        "uncertain": uncertain,
    }


def build_research_context(
    topic: Mapping[str, Any],
    artworks: Sequence[Mapping[str, Any]],
    *,
    cover_artwork: Mapping[str, Any] | None = None,
    library_db: Path | str | None = None,
) -> dict[str, Any]:
    """Assemble the sourced research context for a topic and its selected works."""
    ordered: list[tuple[str, Mapping[str, Any]]] = []
    if cover_artwork is not None:
        ordered.append(("cover", cover_artwork))
    ordered.extend((f"slide_{i + 1}", art) for i, art in enumerate(artworks))
    ids = [_cid(a) for _, a in ordered]

    facts_by_id: dict[str, list[dict[str, str]]] = {}
    period_by_id: dict[str, dict[str, Any]] = {}
    db_status = "not_configured"
    if library_db is not None and Path(library_db).is_file():
        try:
            conn = sqlite3.connect(f"file:{Path(library_db)}?mode=ro", uri=True)
            try:
                facts_by_id = _load_fact_rows(conn, ids)
                period_by_id = _load_period_rows(conn, ids)
                db_status = "read"
            finally:
                conn.close()
        except sqlite3.Error:
            db_status = "unreadable"
    elif library_db is not None:
        db_status = "missing"

    works = [
        _artwork_context(art, slot, facts_by_id.get(_cid(art), []), period_by_id.get(_cid(art), {}))
        for slot, art in ordered
    ]

    artists = Counter(w["artist"] for w in works if w["artist"])
    motif_counts = Counter()
    for w in works:
        for term in {i["term"].lower() for i in (*w["iconography"], *w["subject_terms"])}:
            motif_counts[term] += 1
    shared_motifs = [t for t, n in motif_counts.most_common() if n >= 2][:6]
    years = sorted(y for w in works for y in _years(w["date"]))
    periods = Counter(w["movement_or_period"] for w in works if w["movement_or_period"])
    sources = sorted({n["source_ref"] for w in works for n in w["curator_notes"] if n["source_ref"]}
                     | {w["museum_record_url"] for w in works if w["museum_record_url"]})

    notes_total = sum(len(w["curator_notes"]) for w in works)
    sourced_terms = sum(len(w["iconography"]) + len(w["subject_terms"]) for w in works)
    gaps: list[str] = []
    if not _text(topic.get("description_en")):
        gaps.append("topic_has_no_written_context")
    gaps.append("topic_history_not_sourced")  # topic copy is editorial; no sourced topic-level history exists
    if notes_total == 0:
        gaps.append("no_quotable_curator_notes")
    if not shared_motifs and len(works) > 1:
        gaps.append("no_shared_sourced_motif")
    sufficient = notes_total >= 1 or len(shared_motifs) >= 1

    return {
        "schema_version": SCHEMA_VERSION,
        "knowledge_db": db_status,
        "topic": {
            "title_en": _text(topic.get("title_en")),
            "category": _text(topic.get("category")),
            "context_en": _text(topic.get("description_en")),
            "origin": "editorial",
        },
        "artists": [{"name": a, "works": n} for a, n in artists.most_common()],
        "period": {
            "year_span": [years[0], years[-1]] if years else None,
            "movements": [m for m, _ in periods.most_common(3)],
            "origin": "inference",
        },
        "shared_motifs": {"terms": shared_motifs, "origin": "inference"},
        "works": works,
        "sources": sources,
        "uncertain": gaps,
        "narrative_potential": {
            "curator_notes": notes_total,
            "sourced_terms": sourced_terms,
            "shared_motifs": len(shared_motifs),
            "sufficient": sufficient,
            "origin": "inference",
        },
    }


def research_notes_for_artwork(context: Mapping[str, Any] | None, canonical_id: str) -> dict[str, Any]:
    """Compact, prompt-safe notes for one work (only sourced items, each with its source)."""
    if not context:
        return {}
    work = next((w for w in context.get("works", []) if w.get("canonical_id") == canonical_id), None)
    if not work:
        return {}
    notes: dict[str, Any] = {}
    if work["curator_notes"]:
        note = work["curator_notes"][0]
        notes["curator_note"] = note["text"]
        notes["curator_note_source"] = note["source_ref"] or note["source"]
    # Catalogue terms: official museum terms first, then ID-matched secondary ones.
    items = [*work["iconography"], *work["subject_terms"]]
    terms = list(dict.fromkeys(
        [i["term"] for i in items if not i["secondary"]] + [i["term"] for i in items if i["secondary"]]
    ))
    if terms:
        notes["catalogue_terms"] = terms[:6]
    if work["movement_or_period"]:
        notes["period"] = work["movement_or_period"]
    if work["uncertain"]:
        notes["uncertain"] = list(work["uncertain"])
    return notes


def attach_research_notes(
    artworks: Sequence[dict[str, Any]],
    context: Mapping[str, Any] | None,
) -> None:
    """Attach ``research_notes`` to each artwork dict in place (used by copy and headline code)."""
    for art in artworks:
        notes = research_notes_for_artwork(context, _cid(art))
        if notes:
            art["research_notes"] = notes


def research_lineage(context: Mapping[str, Any] | None) -> dict[str, Any]:
    """Small audit summary for the Studio package: what research existed and where it came from."""
    if not context:
        return {"available": False}
    return {
        "available": True,
        "knowledge_db": context.get("knowledge_db"),
        "curator_notes": context["narrative_potential"]["curator_notes"],
        "sourced_terms": context["narrative_potential"]["sourced_terms"],
        "shared_motifs": list(context["shared_motifs"]["terms"]),
        "sufficient": context["narrative_potential"]["sufficient"],
        "uncertain": list(context.get("uncertain") or []),
        "sources": list(context.get("sources") or [])[:12],
    }
