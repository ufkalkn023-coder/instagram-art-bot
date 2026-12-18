"""Museum record fields the V2 designs need: accession number, size, medium, credit and the
maker's life years.

Every value is read from a museum's own record (``artwork_source_records.payload_json`` in
the knowledge DB, or the local AIC API cache); nothing is guessed. A field a museum does not
publish stays ``None`` and the designs that need it are not offered for that work.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

_CM_PAIR = re.compile(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)(?:\s*[x×]\s*\d+(?:\.\d+)?)?\s*cm", re.I)
_LIFE = re.compile(r"\b(1[0-9]{3})\s*(?:[-–]|to)\s*(1[0-9]{3})\b")


@dataclass(frozen=True)
class MuseumFacts:
    accession: str | None = None
    dimensions_text: str | None = None
    height_cm: float | None = None
    width_cm: float | None = None
    medium: str | None = None
    credit_line: str | None = None
    artist_born: int | None = None
    artist_died: int | None = None


def parse_cm(text: str | None) -> tuple[float, float] | None:
    """First ``H x W cm`` pair in a museum dimension string (height first, as museums write it).

    Cleveland and Mia list several parts; the unframed / image part is preferred when named.
    """
    if not text:
        return None
    for part in re.split(r"[;\r\n]+", text):
        if re.search(r"unframed|image|sheet", part, re.I) or not re.search(r"framed|mount|mat:", part, re.I):
            m = _CM_PAIR.search(part)
            if m:
                return float(m.group(1)), float(m.group(2))
    m = _CM_PAIR.search(text)
    return (float(m.group(1)), float(m.group(2))) if m else None


def cm_text(h: float, w: float) -> str:
    def f(v: float) -> str:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{f(h)} × {f(w)} cm"


def parse_life(text: str | None) -> tuple[int, int] | None:
    m = _LIFE.search(text or "")
    if not m:
        return None
    born, died = int(m.group(1)), int(m.group(2))
    return (born, died) if 0 < died - born < 110 else None


def _first(payload: Mapping[str, Any], *keys: str) -> str | None:
    for k in keys:
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def from_payload(source: str, payload: Mapping[str, Any]) -> MuseumFacts:
    """Map one museum payload onto ``MuseumFacts`` with an explicit per-museum field list."""
    museum = source.split(":", 1)[-1]
    dims = life = None
    if museum == "aic":
        accession = _first(payload, "main_reference_number")
        dims_text = _first(payload, "dimensions")
        medium = _first(payload, "medium_display")
        credit = _first(payload, "credit_line")
        life = parse_life(_first(payload, "artist_display"))
    elif museum == "met":
        accession = _first(payload, "accessionNumber")
        dims_text = _first(payload, "dimensions")
        medium = _first(payload, "medium")
        credit = _first(payload, "creditLine")
        try:
            b, d = int(payload.get("artistBeginDate") or 0), int(payload.get("artistEndDate") or 0)
            life = (b, d) if 0 < d - b < 110 else None
        except ValueError:
            life = None
    elif museum == "cleveland":
        accession = _first(payload, "accession_number")
        dims_text = _first(payload, "measurements")
        medium = _first(payload, "technique")
        credit = _first(payload, "creditline")
        creators = payload.get("creators") or []
        life = parse_life(str(creators[0].get("description") or "")) if len(creators) == 1 else None
    elif museum == "mia":
        accession = _first(payload, "accession_number")
        dims_text = _first(payload, "dimension")
        medium = _first(payload, "medium")
        credit = _first(payload, "creditline")
        life = parse_life(_first(payload, "life_date"))
    elif museum == "vam":
        accession = _first(payload, "accessionNumber")
        dims_text = None
        medium = _first(payload, "materialsAndTechniques")
        credit = _first(payload, "creditLine")
        parts = {d.get("dimension"): d for d in payload.get("dimensions") or [] if isinstance(d, dict)}
        h, w = parts.get("Height"), parts.get("Width")
        if h and w and h.get("unit") == "cm" and w.get("unit") == "cm":
            try:
                dims = (float(h["value"]), float(w["value"]))
            except (TypeError, ValueError):
                dims = None
    elif museum == "walters":
        accession, dims_text, medium, credit = _first(payload, "AccessionNumber"), None, None, None
    else:
        accession, dims_text, medium, credit = None, None, None, None
    dims = dims or parse_cm(dims_text)
    return MuseumFacts(
        accession=accession,
        dimensions_text=cm_text(*dims) if dims else None,
        height_cm=dims[0] if dims else None,
        width_cm=dims[1] if dims else None,
        medium=medium,
        credit_line=credit,
        artist_born=life[0] if life else None,
        artist_died=life[1] if life else None,
    )


def _merge(a: MuseumFacts, b: MuseumFacts) -> MuseumFacts:
    return MuseumFacts(**{k: getattr(a, k) if getattr(a, k) is not None else getattr(b, k)
                          for k in MuseumFacts.__dataclass_fields__})


def load_facts(canonical_id: str, *, db: sqlite3.Connection | None = None,
               aic_cache: Path | None = None) -> MuseumFacts:
    """Facts for one work: the AIC API cache first (fullest AIC record), then the DB payloads."""
    facts = MuseumFacts()
    if canonical_id.startswith("aic_") and aic_cache is not None:
        path = Path(aic_cache) / f"{canonical_id[4:]}.json"
        if path.is_file():
            facts = _merge(facts, from_payload("museum:aic", json.loads(path.read_text(encoding="utf-8"))))
    if db is not None:
        rows = db.execute(
            "select source, payload_json from artwork_source_records where canonical_id = ? and source like 'museum:%'",
            (canonical_id,)).fetchall()
        for source, payload in rows:
            try:
                data = json.loads(payload or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                facts = _merge(facts, from_payload(source, data))
    return facts
