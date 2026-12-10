"""Pure attribution parsing and producer-fact helpers for museum records.

Follows the Artfolio attribution data contract:
- Visual authorship display names live in ``normalized_artworks.artist_name`` with
  existing ``ATTRIBUTION_ROLES`` prefixes (e.g. ``"Attributed to X"``) preserved,
  source-evidence suffixes (e.g. ``"(signed by artist)"``) stripped, and unknown/
  anonymous works normalized to ``"Unknown Artist"``.
- Structured producer, qualifier, evidence, and original-string provenance facts
  are modeled for ``artwork_facts`` without inventing new columns.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

PRODUCER_ROLES: frozenset[str] = frozenset({
    "artist",
    "painter",
    "illuminator",
    "calligrapher",
    "author",
    "poet",
    "scribe",
    "workshop",
    "engraver",
    "printmaker",
    "photographer",
    "publisher",
    "maker",
    "unspecified",
})

ATTRIBUTION_PREFIXES: dict[str, str] = {
    "attributed to": "Attributed to",
    "copy after": "Copy after",
    "after": "After",
    "workshop of": "Workshop of",
    "follower of": "Follower of",
    "circle of": "Circle of",
    "school of": "School of",
    "manner of": "Manner of",
    "studio of": "Studio of",
    "imitator of": "Imitator of",
}

_SMK_QUALIFIERS: frozenset[str] = frozenset({
    *ATTRIBUTION_PREFIXES.keys(),
    "earlier ascribed to",
})

_EVIDENCE_SUFFIX_RE = re.compile(
    r"\s*\((signed by artist|signed|gesigneerd|mentioned on object)\)\s*$",
    re.IGNORECASE,
)

# Longest phrases first so "copy after" matches before "after".
_PREFIX_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(rf"^{re.escape(phrase)}\s+(.+)$", re.IGNORECASE))
    for phrase in sorted(ATTRIBUTION_PREFIXES, key=len, reverse=True)
)

_ANONYMOUS_LITERALS: frozenset[str] = frozenset({
    "anonymous",
    "anonym",
    "unknown",
    "unknown artist",
    "unidentified",
    "ubekendt",
})

_SMK_PLACEHOLDER_PREFIXES: tuple[str, ...] = ("ubekendt", "unknown", "anonym")

_NON_PRODUCER_FACT_FIELDS: frozenset[str] = frozenset({
    "attribution_qualifier",
    "attribution_evidence",
    "artist_display_original",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class AttributionFact:
    """Structured attribution or producer fact formatted for ``artwork_facts``."""

    field: str
    value: str
    value_id: str | None = None
    source: str = ""
    source_ref: str | None = None
    derivation: str = "official_museum"
    verification_status: str = "source_asserted"
    confidence: str = "high"

    def __post_init__(self) -> None:
        if self.field.startswith("producer:"):
            role = self.field.split(":", 1)[1]
            if role not in PRODUCER_ROLES:
                raise ValueError(f"unknown producer role: {role}")
        elif self.field not in _NON_PRODUCER_FACT_FIELDS:
            raise ValueError(f"unknown attribution fact field: {self.field}")
        if not self.value:
            raise ValueError("fact value must be non-empty")


@dataclass(frozen=True)
class RijksSplit:
    """Result of splitting a Rijksmuseum ``artist_name`` string."""

    raw_artist_name: str
    artist_name: str
    qualifiers: tuple[str, ...]
    evidences: tuple[str, ...]
    producers: tuple[tuple[str, str], ...]
    pattern_category: str

    @property
    def attribution_qualifier(self) -> str:
        return "; ".join(self.qualifiers)

    @property
    def attribution_evidence(self) -> str:
        return "; ".join(self.evidences)


def _dedupe_preserving_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def split_rijks_artist(raw_artist_name: str | None) -> RijksSplit:
    """Split a Rijksmuseum artist string into visual display name + attribution parts.

    Preserves disambiguating name parentheses such as ``(I)``, ``(II)``, and
    ``(Lady)``, keeps visible ``ATTRIBUTION_PREFIXES`` on ``artist_name`` (e.g.
    ``"Attributed to X"``), strips evidence suffixes into ``evidences``, collapses
    duplicated comma-joined names, and normalizes ``"anonymous"`` to
    ``"Unknown Artist"`` while retaining the producer entry.
    """
    raw = "" if raw_artist_name is None else str(raw_artist_name)
    working = raw.strip()
    if not working:
        return RijksSplit(raw, "Unknown Artist", (), (), (), "empty")

    if working.lower() in _ANONYMOUS_LITERALS:
        return RijksSplit(
            raw_artist_name=raw,
            artist_name="Unknown Artist",
            qualifiers=(),
            evidences=(),
            producers=(("unspecified", working),),
            pattern_category="anonymous_literal",
        )

    evidences: list[str] = []
    qualifiers: list[str] = []
    categories: list[str] = []

    while True:
        match = _EVIDENCE_SUFFIX_RE.search(working)
        if not match:
            break
        ev = match.group(1).strip().lower()
        evidences.insert(0, ev)
        categories.append(f"suffix:{ev}")
        working = working[: match.start()].strip()

    for phrase, pat in _PREFIX_PATTERNS:
        match = pat.match(working)
        if match:
            qualifiers.append(phrase)
            categories.insert(0, f"prefix:{phrase}")
            working = match.group(1).strip()
            break

    producer_names: list[str] = []
    if "," in working:
        parts = [p.strip() for p in working.split(",") if p.strip()]
        deduped = _dedupe_preserving_order(parts)
        if len(deduped) < len(parts):
            categories.append("duplicate_comma_name")
            working = ", ".join(deduped)
            producer_names = deduped
        else:
            producer_names = [working]
    elif ";" in working:
        parts = [p.strip() for p in working.split(";") if p.strip()]
        deduped = _dedupe_preserving_order(parts)
        if len(deduped) < len(parts):
            categories.append("duplicate_semicolon_name")
        working = "; ".join(deduped)
        producer_names = deduped
    else:
        producer_names = [working] if working else []

    if not working or working.lower() in _ANONYMOUS_LITERALS:
        producers = (("unspecified", working),) if working else ()
        cat = "+".join(categories) if categories else "anonymous_literal"
        return RijksSplit(
            raw_artist_name=raw,
            artist_name="Unknown Artist",
            qualifiers=tuple(qualifiers),
            evidences=tuple(evidences),
            producers=producers,
            pattern_category=cat,
        )

    display_name = f"{ATTRIBUTION_PREFIXES[qualifiers[0]]} {working}" if qualifiers else working
    producers_out = tuple(
        ("unspecified", name) if name.lower() in _ANONYMOUS_LITERALS else ("artist", name)
        for name in producer_names
    )
    cat = "+".join(categories) if categories else "clean"
    return RijksSplit(
        raw_artist_name=raw,
        artist_name=display_name,
        qualifiers=tuple(qualifiers),
        evidences=tuple(evidences),
        producers=producers_out,
        pattern_category=cat,
    )


def rijks_attribution_facts(
    raw_artist_name: str | None,
    *,
    source_ref: str | None = None,
) -> list[AttributionFact]:
    """Build contract-compliant ``artwork_facts`` entries for a Rijksmuseum artist string."""
    split = split_rijks_artist(raw_artist_name)
    ref = source_ref or None
    src = "museum:rijksmuseum"
    facts: list[AttributionFact] = []
    if split.raw_artist_name.strip():
        facts.append(
            AttributionFact(
                field="artist_display_original",
                value=split.raw_artist_name,
                value_id=None,
                source=src,
                source_ref=ref,
            )
        )
    for role, name in split.producers:
        facts.append(
            AttributionFact(
                field=f"producer:{role}",
                value=name,
                value_id=None,
                source=src,
                source_ref=ref,
            )
        )
    for qual in split.qualifiers:
        facts.append(
            AttributionFact(
                field="attribution_qualifier",
                value=qual,
                value_id=None,
                source=src,
                source_ref=ref,
            )
        )
    for ev in split.evidences:
        facts.append(
            AttributionFact(
                field="attribution_evidence",
                value=ev,
                value_id=None,
                source=src,
                source_ref=ref,
            )
        )
    return facts


def _smk_is_placeholder(name: str) -> bool:
    low = name.strip().lower()
    return low in _ANONYMOUS_LITERALS or low.startswith(_SMK_PLACEHOLDER_PREFIXES)


def _smk_raw_creator_display(entry: Mapping[str, Any]) -> str:
    forename = str(entry.get("creator_forename") or "").strip()
    surname = str(entry.get("creator_surname") or "").strip()
    joined = " ".join(x for x in (forename, surname) if x)
    raw_creator = str(entry.get("creator") or "").strip()
    if not joined or _smk_is_placeholder(joined):
        return raw_creator or joined
    return joined


def smk_producer_facts(
    item: Mapping[str, Any],
    *,
    source_ref: str | None = None,
) -> list[AttributionFact]:
    """Extract all ``production[]`` creators from an SMK record as ``artwork_facts``."""
    src = "museum:smk"
    ref = source_ref or None
    facts: list[AttributionFact] = []

    raw_artists = [str(a).strip() for a in (item.get("artist") or []) if str(a or "").strip()]
    if raw_artists:
        facts.append(
            AttributionFact(
                field="artist_display_original",
                value="; ".join(raw_artists),
                value_id=None,
                source=src,
                source_ref=ref,
            )
        )

    prod = [p for p in (item.get("production") or []) if isinstance(p, Mapping)]
    for entry in prod:
        name = _smk_raw_creator_display(entry)
        if not name:
            continue
        lref = str(entry.get("creator_lref") or "").strip()
        value_id = f"smk:{lref}" if lref else None
        raw_role = str(entry.get("creator_role") or "").strip().lower()

        if _smk_is_placeholder(name):
            facts.append(
                AttributionFact(
                    field="producer:unspecified",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
            if raw_role in _SMK_QUALIFIERS:
                facts.append(
                    AttributionFact(
                        field="attribution_qualifier",
                        value=raw_role,
                        value_id=value_id,
                        source=src,
                        source_ref=ref,
                    )
                )
            continue

        if raw_role in _SMK_QUALIFIERS:
            facts.append(
                AttributionFact(
                    field="producer:artist",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
            facts.append(
                AttributionFact(
                    field="attribution_qualifier",
                    value=raw_role,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
        elif raw_role == "printer":
            facts.append(
                AttributionFact(
                    field="producer:printmaker",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
        elif raw_role in PRODUCER_ROLES:
            facts.append(
                AttributionFact(
                    field=f"producer:{raw_role}",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
        elif not raw_role:
            facts.append(
                AttributionFact(
                    field="producer:artist",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )
        else:
            facts.append(
                AttributionFact(
                    field="producer:maker",
                    value=name,
                    value_id=value_id,
                    source=src,
                    source_ref=ref,
                )
            )

    if not prod:
        for name in raw_artists:
            role = "unspecified" if _smk_is_placeholder(name) else "artist"
            facts.append(
                AttributionFact(
                    field=f"producer:{role}",
                    value=name,
                    value_id=None,
                    source=src,
                    source_ref=ref,
                )
            )

    return facts


def write_attribution_facts(
    conn: sqlite3.Connection,
    canonical_id: str,
    facts: Sequence[AttributionFact],
    *,
    retrieved_at: str | None = None,
) -> int:
    """Idempotently replace attribution/producer facts for ``canonical_id`` per source.

    Only removes ``producer:*``, ``attribution_qualifier``, ``attribution_evidence``,
    and ``artist_display_original`` rows for the sources present in ``facts``;
    other fact fields (e.g. ``iconclass``, ``description``) are never touched.
    """
    if not facts:
        return 0
    now = retrieved_at or _utc_now()
    sources = sorted({f.source for f in facts if f.source})
    for src in sources:
        conn.execute(
            "DELETE FROM artwork_facts WHERE canonical_id = ? AND source = ? "
            "AND (field LIKE 'producer:%' OR field IN ('attribution_qualifier', 'attribution_evidence', 'artist_display_original'))",
            (canonical_id, src),
        )
    inserted = 0
    for fact in facts:
        cur = conn.execute(
            "INSERT OR IGNORE INTO artwork_facts "
            "(canonical_id, field, value, value_id, source, source_ref, retrieved_at, derivation, verification_status, confidence) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                canonical_id,
                fact.field,
                fact.value,
                fact.value_id,
                fact.source,
                fact.source_ref,
                now,
                fact.derivation,
                fact.verification_status,
                fact.confidence,
            ),
        )
        inserted += cur.rowcount
    return inserted
