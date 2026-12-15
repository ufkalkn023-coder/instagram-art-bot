"""Does the image show what the museum record says? (owner decision 2026-12-15, backlog #114)

A wrong file behind a record (a mixed-up Commons file, a museum placeholder, a scanned label
page) would publish a confident caption over the wrong picture. This check reads the image
with Apple Vision (``tools/classify_image.swift``: scene labels and face count, on-device, no
model download) and compares it with the record's title. It is conservative: it only speaks
when the evidence is clear and abstains otherwise.

Mismatch reasons:

* ``blank_image``: the image is (almost) one flat colour, a placeholder rather than a work;
* ``text_page``: Vision sees a text page and no artwork, while the record is not a manuscript,
  book, album or inscription;
* ``subject_not_seen:<subjects>``: the title names people, flowers, ships, horses, dogs or fruit,
  Vision reads clear content labels, and none of the named subjects is among them (nor a face
  for people).

Measured on 1,138 library images (2026-12-15): on true record/image pairs the subject rule
decided 215 and flagged 3 (1.4%); on shuffled pairs it flagged 34% of the ones it decided.
No true image was blank or a text page outside manuscripts. Where Vision cannot run the result
is ``unavailable`` and nothing is blocked.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from src.vision_tools import run_tool

BLANK_STD = 0.012  # luminance std; the flattest true work in the library measured 0.03
CONTENT_MIN = 0.3  # the top non-generic Vision label must be at least this sure
LABEL_MIN = 0.05
TEXT_PAGE_MIN = 0.6
ART_MAX_FOR_TEXT_PAGE = 0.2

SUBJECTS: dict[str, tuple[str, frozenset[str]]] = {
    "people": (r"portrait|self-portrait|\bwom[ae]n\b|\bm[ae]n\b|\bgirls?\b|\bboys?\b|\blad(?:y|ies)\b|gentleman|"
               r"\bchild(?:ren)?\b|madonna|\bfamily\b|\bmother\b|\bking\b|\bqueen\b|\bprinc(?:e|ess)\b|musicians?|"
               r"dancers?|bathers?|\bplayers?\b|nymphs?|shepherds?|peasants?|soldiers?|\bbride\b|\bwife\b|daughter|"
               r"\bmonks?\b|\bpope\b",
               frozenset({"people", "adult", "child", "baby", "crowd"})),
    "flowers": (r"\bflowers?\b|bouquet|\broses\b|tulips?|lilies|peonies|chrysanthemums?|\birises\b|poppies|sunflowers?",
                frozenset({"flower", "plant", "decorative_plant", "blossom", "foliage", "bouquet", "rose",
                           "flower_arrangement", "vase", "container"})),
    "ships": (r"\bships?\b|\bboats?\b|sailboats?|\bsailing\b|harbou?r|\bfleet\b|frigates?|regatta",
              frozenset({"boat", "sailboat", "watercraft", "ship", "vehicle", "conveyance", "machine", "water",
                         "ocean", "water_body", "liquid"})),
    "horses": (r"\bhorses?\b|horseman|\briders?\b|cavalry|equestrian",
               frozenset({"horse", "animal", "mammal", "ungulates"})),
    "dogs": (r"\bdogs?\b|\bhounds?\b", frozenset({"dog", "animal", "mammal", "canine"})),
    "fruit": (r"\bfruits?\b|\bapples\b|\bpears\b|\bgrapes\b|\bmelons?\b|\bpeaches\b|\blemons\b|\boranges\b|"
              r"\bcherries\b|\bplums\b",
              frozenset({"fruit", "food", "grape", "apple", "produce", "citrus_fruit", "tableware", "plate",
                         "utensil", "container"})),
}
GENERIC_LABELS = frozenset({
    "art", "painting", "illustrations", "drawing", "decoration", "frame", "material", "textile", "document",
    "printed_page", "handwriting", "book", "map", "envelope", "graffiti", "sketch", "paper", "wood_processed",
    "structure", "statue", "sculpture", "pattern", "abstract",
})
TEXT_LABELS = frozenset({"document", "printed_page", "handwriting", "text", "envelope", "receipt", "screenshot"})
ART_LABELS = frozenset({"art", "painting", "illustrations", "drawing"})
BOOKISH = ("manuscript", "book", "calligraph", "folio", "page", "letter", "album", "codex", "qur", "koran",
           "text", "inscription", "leaf", "poem", "sutra", "scroll")


def expected_subjects(title: object) -> list[str]:
    text = str(title or "").lower()
    return [name for name, (pattern, _) in SUBJECTS.items() if re.search(pattern, text)]


def _blank(path: Path) -> bool:
    with Image.open(path) as im:
        gray = im.convert("L")
        gray.thumbnail((256, 256))
        return float(np.asarray(gray, dtype=np.float32).std() / 255) < BLANK_STD


@lru_cache(maxsize=512)
def _vision(path: str, mtime_ns: int) -> dict[str, Any] | None:  # noqa: ARG001 - mtime keys the cache
    result = run_tool("classify_image", Path(path))
    return result if isinstance(result, dict) else None


def _top(labels: list[dict[str, Any]], ids: frozenset[str]) -> float:
    return max([float(item["confidence"]) for item in labels if item.get("id") in ids] or [0.0])


def judge(record: Mapping[str, Any], vision: Mapping[str, Any]) -> dict[str, Any]:
    """Verdict from a record and Vision's ``{"labels", "faces"}`` (pure; see module docstring)."""
    labels = [dict(item) for item in vision.get("labels") or [] if isinstance(item, Mapping)]
    labels.sort(key=lambda item: -float(item.get("confidence", 0)))
    faces = int(vision.get("faces") or 0)
    summary = [f"{item['id']}:{float(item['confidence']):.2f}" for item in labels[:6]]
    record_text = " ".join(str(record.get(k) or "") for k in ("title", "classification", "medium")).lower()
    if (_top(labels, TEXT_LABELS) >= TEXT_PAGE_MIN and _top(labels, ART_LABELS) < ART_MAX_FOR_TEXT_PAGE
            and not any(word in record_text for word in BOOKISH)):
        return {"status": "mismatch", "reason": "text_page", "labels": summary, "faces": faces}
    subjects = expected_subjects(record.get("title"))
    if not subjects:
        return {"status": "no_expectation", "labels": summary, "faces": faces}
    content = [item for item in labels if item.get("id") not in GENERIC_LABELS]
    if not content or float(content[0]["confidence"]) < CONTENT_MIN:
        return {"status": "uncertain", "expected": subjects, "labels": summary, "faces": faces}
    seen = {item["id"] for item in labels if float(item.get("confidence", 0)) >= LABEL_MIN}
    for name in subjects:
        if seen & SUBJECTS[name][1] or (name == "people" and faces > 0):
            return {"status": "match", "expected": subjects, "labels": summary, "faces": faces}
    return {"status": "mismatch", "reason": "subject_not_seen:" + ",".join(subjects), "expected": subjects,
            "labels": summary, "faces": faces}


def check_artwork(record: Mapping[str, Any], image_path: Path) -> dict[str, Any]:
    """Verdict for one work's local image; ``unavailable`` when it cannot be read or judged."""
    path = Path(image_path)
    if not path.is_file():
        return {"status": "unavailable", "reason": "image_missing"}
    try:
        if _blank(path):
            return {"status": "mismatch", "reason": "blank_image"}
        vision = _vision(str(path.resolve()), path.stat().st_mtime_ns)
    except Exception as error:  # an unreadable image is for other checks; never block here
        return {"status": "unavailable", "reason": f"{type(error).__name__}"}
    if vision is None:
        return {"status": "unavailable", "reason": "vision_unavailable"}
    return judge(record, vision)


def image_path_of(artwork: Mapping[str, Any]) -> Path | None:
    value = artwork.get("image_path") or artwork.get("path") or artwork.get("local_path")
    return Path(str(value)) if value else None


def package_mismatches(artworks: list[Mapping[str, Any]]) -> list[str]:
    """Gate codes ``image_record_mismatch:<id>:<reason>`` for works whose image is clearly wrong."""
    codes = []
    for art in artworks:
        path = image_path_of(art)
        if path is None:
            continue
        verdict = check_artwork(art, path)
        if verdict["status"] == "mismatch":
            cid = str(art.get("canonical_id") or art.get("id") or "unknown")
            codes.append(f"image_record_mismatch:{cid}:{verdict['reason']}")
    return codes
