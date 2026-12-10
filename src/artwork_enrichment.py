"""Provenance-tracked metadata enrichment for the artwork library.

Additive tables beside ``normalized_artworks`` (which is never modified here):

* ``artwork_source_records``: raw payload per (artwork, source) as fetched, so
  runs resume without refetching and original records stay auditable.
* ``artwork_identifiers``: cross-source identifiers (accession number, Wikidata
  QID) with the match method and confidence that produced them.
* ``artwork_facts``: one row per fact with value, source, reference, retrieval
  date, derivation (official museum, secondary structured, inferred),
  verification status and confidence.
* ``vocabulary_terms``: cached controlled-vocabulary labels (Iconclass).

Facts from one source replace only that source's earlier facts for the same
artwork. Sources never overwrite each other; conflicts stay visible side by
side. Dropping these four tables (plus re-running the FTS rebuild) fully
reverts the enrichment.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS artwork_source_records (
    canonical_id TEXT NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT,
    retrieved_at TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT,
    PRIMARY KEY (canonical_id, source)
);
CREATE TABLE IF NOT EXISTS artwork_identifiers (
    canonical_id TEXT NOT NULL,
    scheme TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    match_method TEXT NOT NULL,
    confidence TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT,
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (canonical_id, scheme, value, source)
);
CREATE INDEX IF NOT EXISTS idx_identifiers_value ON artwork_identifiers (scheme, value);
CREATE TABLE IF NOT EXISTS artwork_facts (
    canonical_id TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    value_id TEXT,
    source TEXT NOT NULL,
    source_ref TEXT,
    retrieved_at TEXT NOT NULL,
    derivation TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    confidence TEXT NOT NULL,
    UNIQUE (canonical_id, field, value, source)
);
CREATE INDEX IF NOT EXISTS idx_facts_cid ON artwork_facts (canonical_id);
CREATE INDEX IF NOT EXISTS idx_facts_field ON artwork_facts (field, value_id);
CREATE TABLE IF NOT EXISTS vocabulary_terms (
    scheme TEXT NOT NULL,
    term_id TEXT NOT NULL,
    label_en TEXT,
    retrieved_at TEXT NOT NULL,
    payload_json TEXT,
    PRIMARY KEY (scheme, term_id)
);
"""

ENRICHMENT_TABLES = ("artwork_source_records", "artwork_identifiers", "artwork_facts", "vocabulary_terms")

DERIVATIONS = ("official_museum", "secondary_structured", "inferred")
# Short, structured descriptors of what a work shows or belongs to.
TERM_FIELDS = ("depicts", "iconclass", "subject", "theme", "genre", "movement", "style", "keyword")
PROSE_FIELDS = ("description",)
# Archival facts kept for research and captions, never used for topic matching.
ARCHIVAL_FIELDS = ("provenance", "exhibition_history", "bibliography", "alt_title", "school", "place")
ALL_FIELDS = TERM_FIELDS + PROSE_FIELDS + ARCHIVAL_FIELDS

# Only these facts may influence curation.
TRUSTED_STATUSES = ("source_asserted", "id_matched")

# Fields that state what a work is about as a whole (Wikidata P921 main subject, genre),
# as opposed to depicted-content tags (P180 depicts, Iconclass, museum keyword lists)
# that may name only a minor element.
MAIN_SUBJECT_FIELDS = {("subject", "wikidata"), ("genre", None)}

# Museum prose may be quoted to viewers only from sources whose open-data terms were
# verified (CC0 collection data). V&A and Mia text terms are unverified, so their prose
# is kept as internal selection evidence and never reaches the quotable description.
QUOTABLE_PROSE_SOURCES = frozenset({
    "museum:aic", "museum:cleveland", "museum:met", "museum:nga", "museum:walters", "museum:rijksmuseum",
})

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_CENTURY_RE = re.compile(r"^(\d{1,2}(st|nd|rd|th)|[a-z]+teenth|twentieth|nineteenth) century$", re.I)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_text(value: Any, *, limit: int = 4000) -> str:
    text = html.unescape(_TAG_RE.sub(" ", str(value or "")))
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit]


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def has_enrichment(conn: sqlite3.Connection) -> bool:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return "artwork_facts" in names


@dataclass(frozen=True)
class Fact:
    field: str
    value: str
    derivation: str
    verification_status: str
    confidence: str
    value_id: str | None = None

    def __post_init__(self) -> None:
        if self.field not in ALL_FIELDS:
            raise ValueError(f"unknown fact field: {self.field}")
        if self.derivation not in DERIVATIONS:
            raise ValueError(f"unknown derivation: {self.derivation}")


def official(field: str, value: Any, value_id: str | None = None) -> Fact | None:
    """A fact stated by the holding museum's own record."""
    limit = 4000 if field in PROSE_FIELDS + ARCHIVAL_FIELDS else 200
    text = clean_text(value, limit=limit)
    if not text:
        return None
    return Fact(field, text, "official_museum", "source_asserted", "high", value_id)


# --- Raw record cache ---------------------------------------------------------


def get_raw(conn: sqlite3.Connection, canonical_id: str, source: str) -> tuple[str, Any] | None:
    row = conn.execute(
        "SELECT status, payload_json FROM artwork_source_records WHERE canonical_id=? AND source=?",
        (canonical_id, source),
    ).fetchone()
    if row is None:
        return None
    return row[0], (json.loads(row[1]) if row[1] else None)


def store_raw(
    conn: sqlite3.Connection,
    canonical_id: str,
    source: str,
    *,
    status: str,
    payload: Any = None,
    source_ref: str | None = None,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO artwork_source_records VALUES (?,?,?,?,?,?)",
        (
            canonical_id,
            source,
            source_ref,
            utc_now(),
            status,
            json.dumps(payload, ensure_ascii=False) if payload is not None else None,
        ),
    )


def replace_facts(
    conn: sqlite3.Connection,
    canonical_id: str,
    source: str,
    facts: Iterable[Fact | None],
    *,
    source_ref: str | None,
) -> int:
    """Replace this source's facts for one artwork. Other sources are untouched."""
    conn.execute("DELETE FROM artwork_facts WHERE canonical_id=? AND source=?", (canonical_id, source))
    now = utc_now()
    count = 0
    for fact in facts:
        if fact is None:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO artwork_facts VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                canonical_id,
                fact.field,
                fact.value,
                fact.value_id,
                source,
                source_ref,
                now,
                fact.derivation,
                fact.verification_status,
                fact.confidence,
            ),
        )
        count += cur.rowcount
    return count


def upsert_identifier(
    conn: sqlite3.Connection,
    canonical_id: str,
    scheme: str,
    value: str,
    *,
    source: str,
    match_method: str,
    confidence: str,
    status: str,
    note: str | None = None,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO artwork_identifiers VALUES (?,?,?,?,?,?,?,?,?)",
        (canonical_id, scheme, str(value).strip(), source, match_method, confidence, status, note, utc_now()),
    )


# --- Official museum extractors -------------------------------------------------
# Each takes the raw payload exactly as fetched and returns (facts, identifiers).
# identifiers: list of (scheme, value, match_method).


def _keep_style(term: str) -> bool:
    return bool(term) and not _CENTURY_RE.match(term.strip())


def extract_aic(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = []
    facts += [official("subject", t) for t in d.get("subject_titles") or []]
    facts += [official("style", t) for t in d.get("style_titles") or [] if _keep_style(str(t))]
    facts.append(official("description", d.get("description") or d.get("short_description")))
    facts.append(official("provenance", d.get("provenance_text")))
    facts.append(official("exhibition_history", d.get("exhibition_history")))
    facts.append(official("bibliography", d.get("publication_history")))
    facts.append(official("place", d.get("place_of_origin")))
    ids = [("accession_number", str(d["main_reference_number"]), "museum_record")] if d.get("main_reference_number") else []
    return facts, ids


def extract_cleveland(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = [
        official("description", d.get("description")),
        official("description", d.get("did_you_know")),
    ]
    facts += [official("alt_title", t) for t in d.get("alternate_titles") or []]
    prov = "; ".join(clean_text(p.get("description")) for p in d.get("provenance") or [] if isinstance(p, Mapping))
    facts.append(official("provenance", prov))
    legacy = (d.get("exhibitions") or {}).get("legacy") or []
    facts += [official("exhibition_history", e.get("description") if isinstance(e, Mapping) else e) for e in legacy[:30]]
    facts += [official("bibliography", c.get("citation") if isinstance(c, Mapping) else c) for c in (d.get("citations") or [])[:30]]
    ids = []
    if d.get("accession_number"):
        ids.append(("accession_number", str(d["accession_number"]), "museum_record"))
    if d.get("wikidata_id"):
        ids.append(("wikidata_qid", str(d["wikidata_id"]).rsplit("/", 1)[-1], "museum_declared"))
    return facts, ids


def extract_met(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = []
    for tag in d.get("tags") or []:
        if not isinstance(tag, Mapping):
            continue
        qid = str(tag.get("Wikidata_URL") or "").rsplit("/", 1)[-1] or None
        facts.append(official("subject", tag.get("term"), qid))
    ids = []
    if d.get("accessionNumber"):
        ids.append(("accession_number", str(d["accessionNumber"]), "museum_record"))
    qid = str(d.get("objectWikidata_URL") or "").rsplit("/", 1)[-1]
    if qid.startswith("Q"):
        ids.append(("wikidata_qid", qid, "museum_declared"))
    return facts, ids


def extract_mia(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts = [official("description", d.get("text") or d.get("description")), official("provenance", d.get("provenance"))]
    ids = [("accession_number", str(d["accession_number"]), "museum_record")] if d.get("accession_number") else []
    return facts, ids


def extract_vam(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = []
    for key in ("contentPeople", "contentConcepts", "contentEvents", "contentOthers", "contentLiteraryRefs"):
        for node in d.get(key) or []:
            if isinstance(node, Mapping):
                facts.append(official("depicts", node.get("text") or node.get("name"), node.get("id")))
    for node in d.get("contentPlaces") or []:
        if isinstance(node, Mapping):
            facts.append(official("depicts", node.get("text") or node.get("name"), node.get("id")))
    facts += [official("style", s.get("text"), s.get("id")) for s in d.get("styles") or [] if isinstance(s, Mapping)]
    for key in ("summaryDescription", "contentDescription", "physicalDescription"):
        facts.append(official("description", d.get(key)))
    facts.append(official("provenance", d.get("objectHistory")))
    facts += [
        official("bibliography", (b.get("reference") or {}).get("text") if isinstance(b, Mapping) else b)
        for b in (d.get("bibliographicReferences") or [])[:30]
    ]
    ids = [("accession_number", str(d["accessionNumber"]), "museum_record")] if d.get("accessionNumber") else []
    return facts, ids


def extract_rijksmuseum(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts = [official("iconclass", n, n) for n in d.get("iconclass") or []]
    ids = [("accession_number", str(d["object_number"]), "museum_record")] if d.get("object_number") else []
    return facts, ids


_NGA_TERM_FIELDS = {"Keyword": "keyword", "Theme": "theme", "Style": "style", "School": "school",
                    "Place Executed": "place", "Systematic Catalogue Volume": "bibliography"}


def extract_nga(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = []
    for row in d.get("terms") or []:
        field = _NGA_TERM_FIELDS.get(str(row.get("termtype")))
        term = str(row.get("term") or "")
        # Header-like placeholder rows ("Keywords", "Themes") carry no meaning.
        if field and term not in {"Keywords", "Themes", "Styles", "Schools"}:
            facts.append(official(field, term, str(row.get("termid") or "") or None))
    return facts, []


def extract_walters(d: Mapping[str, Any]) -> tuple[list[Fact | None], list[tuple[str, str, str]]]:
    facts: list[Fact | None] = []
    facts += [official("keyword", k) for k in re.split(r"[;|,]", str(d.get("Keywords") or "")) if k.strip()]
    facts.append(official("style", d.get("Style")))
    facts.append(official("style", d.get("Period")))
    facts.append(official("description", d.get("Description")))
    facts.append(official("provenance", d.get("Provenance")))
    facts += [official("exhibition_history", e) for e in str(d.get("Exhibitions") or "").split("|") if e.strip()]
    ids = [("accession_number", str(d["AccessionNumber"]), "museum_record")] if d.get("AccessionNumber") else []
    return facts, ids


OFFICIAL_EXTRACTORS = {
    "aic": extract_aic,
    "cleveland": extract_cleveland,
    "met": extract_met,
    "mia": extract_mia,
    "vam": extract_vam,
    "rijksmuseum": extract_rijksmuseum,
    "nga": extract_nga,
    "walters": extract_walters,
}


# --- Wikidata ---------------------------------------------------------------------

# Museum-specific Wikidata identifier properties (exact, one item per object).
WIKIDATA_MUSEUM_ID_PROPS = {
    "met": "P3634",
    "aic": "P4610",
    "nga": "P4683",
    "walters": "P4713",
    "mia": "P4712",
    "vam": "P3929",
}
# Fallback: inventory number (P217) qualified by collection (P195).
WIKIDATA_COLLECTIONS = {
    "rijksmuseum": "Q190804",
    "smk": "Q671384",
    "stadel": "Q163804",
    "cleveland": "Q657415",
    "met": "Q160236",
    "aic": "Q239303",
    "nga": "Q214867",
    "walters": "Q210081",
    "mia": "Q1700481",
    "vam": "Q213322",
}
WIKIDATA_FACT_PROPS = {"P180": "depicts", "P1257": "iconclass", "P136": "genre", "P135": "movement", "P921": "subject"}

_SURNAME_SKIP = {"van", "von", "de", "der", "den", "la", "le", "di", "da", "del", "the", "and", "workshop", "of",
                 "follower", "circle", "attributed", "to", "after", "style", "school", "manner", "studio", "copy"}


def _name_tokens(name: str) -> set[str]:
    import unicodedata

    norm = unicodedata.normalize("NFKD", name.lower())
    norm = "".join(c for c in norm if not unicodedata.combining(c))
    return {t for t in re.findall(r"[a-z]{3,}", norm) if t not in _SURNAME_SKIP}


def _names_overlap(ours: set[str], theirs: set[str]) -> bool:
    """Shared token or 5-letter stem: 'canaletto'/'canal' agree; 'basavana'/'basawan' stay a review case."""
    if ours & theirs:
        return True
    return any(a[:5] == b[:5] for a in ours for b in theirs if len(a) >= 5 and len(b) >= 5)


def wikidata_sanity(
    *,
    artist_name: str,
    year_span: tuple[int, int] | None,
    wd_creators: Sequence[str],
    wd_years: Sequence[int],
) -> tuple[str, list[str]]:
    """Cross-check an ID-based Wikidata match against our record.

    Returns (verdict, notes); verdict is 'ok', 'review' (one signal disagrees) or
    'conflict' (both disagree). Missing signals never count as disagreement.
    """
    notes: list[str] = []
    disagreements = 0
    ours = _name_tokens(artist_name or "")
    anonymous = not ours or ours & {"unknown", "anonymous", "unidentified"}
    # Blank-node creators are Wikidata "unknown value" statements: no signal.
    named = [c for c in wd_creators if not c.startswith("http")]
    if named and not anonymous:
        theirs = set().union(*(_name_tokens(c) for c in named))
        if theirs and not _names_overlap(ours, theirs):
            disagreements += 1
            notes.append(f"creator_mismatch:{'|'.join(wd_creators)[:80]}")
    if wd_years and year_span:
        lo, hi = year_span
        if not any(lo - 30 <= y <= hi + 30 for y in wd_years):
            disagreements += 1
            notes.append(f"date_mismatch:{wd_years[0]}")
    if disagreements >= 2:
        return "conflict", notes
    return ("review" if disagreements else "ok"), notes


def wikidata_facts(
    props: Mapping[str, Sequence[tuple[str, str]]],
    *,
    verdict: str,
) -> list[Fact]:
    """Facts from a matched Wikidata item. props: pid -> [(value_id, label)]."""
    status, confidence = {
        "ok": ("id_matched", "high"),
        "review": ("needs_review", "medium"),
    }.get(verdict, ("conflict", "low"))
    facts = []
    for pid, field in WIKIDATA_FACT_PROPS.items():
        for value_id, label in props.get(pid, ()):
            text = clean_text(label or value_id, limit=200)
            # Unlabelled items (label == QID) say nothing a reader can use.
            if not text or re.fullmatch(r"Q\d+", text):
                continue
            facts.append(Fact(field, text, "secondary_structured", status, confidence, value_id))
    return facts


# Official tags that describe form, colour, cataloguing or the holding museum rather
# than what a work shows (found in the Phase 5 independent audit). They stay in
# artwork_facts as recorded, but are not offered to curation as depicted terms.
_NON_SUBJECT_TERM_RE = re.compile(
    r"\((colou?r)\)$|^(study|studies|sketch|sketches|time of day|keywords?|themes?|"
    r"botanical illustration|natural history|victoria and albert museum|art institute of chicago)$",
    re.I,
)
_LATIN_RE = re.compile(r"[A-Za-z]")


def is_curation_term(term: str) -> bool:
    text = term.strip()
    return bool(text) and bool(_LATIN_RE.search(text)) and not _NON_SUBJECT_TERM_RE.search(text)


def iconclass_short_label(label: str) -> str:
    """'the Annunciation: Mary, usually reading, ...' -> 'the Annunciation'."""
    head = label.split(":", 1)[0].strip()
    head = re.sub(r"^\(\+?\d+\)\s*", "", head)
    return head[:160]


# --- Read side (used by the curatorial selector) ------------------------------------


def load_enrichment(
    conn: sqlite3.Connection,
    canonical_ids: Sequence[str],
) -> dict[str, dict[str, list[str]]]:
    """Trusted, curation-usable enrichment per artwork.

    Returns {cid: {"terms", "main", "prose", "restricted_prose", "sources", "derived_terms",
    "derived_main"}} using only official museum facts and high-confidence ID-matched secondary
    facts. ``derived_terms`` / ``derived_main`` list the terms no holding-museum fact asserts
    (Wikidata and other secondary sources only); they may support but never alone make a
    work a primary candidate. Iconclass notations are resolved to short English labels when cached.
    """
    if not canonical_ids or not has_enrichment(conn):
        return {}
    out: dict[str, dict[str, list[str]]] = {}
    fields = TERM_FIELDS + PROSE_FIELDS
    marks_f = ",".join("?" for _ in fields)
    marks_s = ",".join("?" for _ in TRUSTED_STATUSES)
    ids = list(dict.fromkeys(str(c) for c in canonical_ids if c))
    museum_backed: dict[str, set[str]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT f.canonical_id, f.field, f.value, f.source, v.label_en, f.derivation "
            "FROM artwork_facts f LEFT JOIN vocabulary_terms v "
            "ON f.field = 'iconclass' AND v.scheme = 'iconclass' AND v.term_id = f.value_id "
            f"WHERE f.canonical_id IN ({marks}) AND f.field IN ({marks_f}) "
            f"AND f.verification_status IN ({marks_s}) AND f.confidence = 'high' "
            "ORDER BY f.canonical_id, f.field, f.source",
            [*chunk, *fields, *TRUSTED_STATUSES],
        ).fetchall()
        for cid, field, value, source, icon_label, derivation in rows:
            if field in PROSE_FIELDS and derivation != "official_museum":
                continue  # quotable prose must come from the holding museum
            if field == "iconclass":
                if not icon_label:
                    continue  # a bare notation is not matchable text
                value = iconclass_short_label(icon_label)
            if field in TERM_FIELDS and not is_curation_term(value):
                continue
            entry = out.setdefault(cid, {"terms": [], "main": [], "prose": [], "restricted_prose": [], "sources": []})
            if field in TERM_FIELDS and derivation == "official_museum":
                museum_backed.setdefault(cid, set()).add(value.lower())
            if field in PROSE_FIELDS:
                buckets = [entry["prose"] if source in QUOTABLE_PROSE_SOURCES else entry["restricted_prose"]]
            else:
                buckets = [entry["terms"]]
                if (field, source) in MAIN_SUBJECT_FIELDS or (field, None) in MAIN_SUBJECT_FIELDS:
                    buckets.append(entry["main"])
            for bucket in buckets:
                if value.lower() not in {v.lower() for v in bucket}:
                    bucket.append(value)
            if source not in entry["sources"]:
                entry["sources"].append(source)
    for cid, entry in out.items():
        backed = museum_backed.get(cid, set())
        entry["derived_terms"] = [t for t in entry["terms"] if t.lower() not in backed]
        entry["derived_main"] = [t for t in entry["main"] if t.lower() not in backed]
    return out


def merge_into_record(rec: dict[str, Any], enrichment: Mapping[str, list[str]] | None) -> dict[str, Any]:
    """Append trusted terms to subjects; official museum prose to description.

    Raw museum subjects come first and are never altered; enrichment is
    appended (deduplicated) and also kept under ``enrichment`` for audit.
    """
    if not enrichment:
        return rec
    subjects = list(rec.get("subjects") or [])
    seen = {str(s).strip().lower() for s in subjects}
    added_terms = []
    for term in [*enrichment.get("terms", []), *enrichment.get("prose", [])]:
        key = term.strip().lower()
        if key and key not in seen:
            seen.add(key)
            subjects.append(term)
            added_terms.append(term)
    rec["subjects"] = subjects
    # ``description`` is the corpus a "Museum note" quote must appear in, so it
    # only ever gains the holding museum's own prose, never Wikidata labels.
    description = str(rec.get("description") or "")
    for prose in enrichment.get("prose", []):
        if prose not in description:
            description = f"{description} {prose}".strip()
    rec["description"] = description
    rec["depicted_terms"] = list(enrichment.get("terms", []))
    rec["main_subject_terms"] = list(enrichment.get("main", []))
    # Terms only a secondary source asserts (and the museum's own subjects do not name):
    # the selector keeps them apart from museum tags (they cannot make a work primary alone).
    raw_museum = {str(s).strip().lower() for s in rec.get("subjects") or () if str(s).strip()} - {
        t.strip().lower() for t in added_terms}
    rec["derived_subject_terms"] = [
        t for t in enrichment.get("derived_terms", []) if t.strip().lower() not in raw_museum]
    rec["derived_main_subject_terms"] = [
        t for t in enrichment.get("derived_main", []) if t.strip().lower() not in raw_museum]
    # Selection may read these; captions may not quote them (see QUOTABLE_PROSE_SOURCES).
    rec["evidence_notes"] = list(enrichment.get("restricted_prose", []))
    rec["enrichment"] = {"sources": list(enrichment.get("sources", [])), "added": len(added_terms)}
    return rec


def register_sql_functions(conn: sqlite3.Connection) -> None:
    """SQL helpers so the FTS column applies the same term filter as ``load_enrichment``."""
    conn.create_function("curation_term", 1, lambda v: int(is_curation_term(str(v or ""))), deterministic=True)
    conn.create_function("iconclass_short", 1, lambda v: iconclass_short_label(str(v or "")), deterministic=True)


# Requires register_sql_functions(conn). Misleading tags the selector never sees
# (colour terms, "study", museum names) must not make a work findable either.
ENRICHMENT_FTS_SQL = (
    "COALESCE((SELECT group_concat(f.value, ' ') FROM artwork_facts f "
    "WHERE f.canonical_id = n.canonical_id "
    "AND f.field IN ('depicts','subject','theme','genre','movement','style','keyword') "
    "AND f.verification_status IN ('source_asserted','id_matched') AND f.confidence = 'high' "
    "AND curation_term(f.value)), '') || ' ' || "
    "COALESCE((SELECT group_concat(iconclass_short(v.label_en), ' ') FROM artwork_facts f "
    "JOIN vocabulary_terms v ON v.scheme = 'iconclass' AND v.term_id = f.value_id "
    "WHERE f.canonical_id = n.canonical_id AND f.field = 'iconclass' "
    "AND f.verification_status IN ('source_asserted','id_matched') AND f.confidence = 'high' "
    "AND curation_term(iconclass_short(v.label_en))), '')"
)
