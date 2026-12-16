"""Seed groups for work-first topics (backlog #298, owner request 2026-12-16).

Instead of a written topic looking for works, a group of publish_ready works that share one
museum record fact (depicts=boat, genre=self-portrait, ...) goes to the spec writer, which
looks at them and writes the topic last. Measured 2026-12-16 (output/curation/workfirst2_2026-12):
56 of 56 promoted works fit their topic, against 74% for written topics on holdout2.

Pure helpers: the caller reads the library and ``artwork_facts`` (read-only) and passes rows.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

# Record fields that name what a work shows, most specific first (a value found in two
# fields keeps the first field's group).
FIELDS = ("depicts", "iconclass", "subject", "theme", "genre", "keyword")
MIN_WORKS, MIN_ARTISTS, MIN_MUSEUMS = 20, 5, 2
GROUP_WORKS, PER_MUSEUM, PER_ARTIST = 24, 6, 3
# Values that fit almost any picture, so a group built on them has no shared observation.
GENERIC = frozenset("""woman women man men portrait portraits painting paintings figure figures people person art
artwork artworks nudity nude sitting standing girl boy child children human humans adult female male drawing
drawings print prints work works object objects image images unknown general various other religion religious
history genre scene scenes""".split())
# Institution names, credit lines and dates sit in the same fields and are not subjects.
_NOT_A_SUBJECT = re.compile(r"\d|collection|museum|gallery|department|rijksmuseum|bequest|gift|purchase|fund", re.I)


def normal_value(value: object) -> str:
    """Lower-case fact value, or '' when it cannot seed a group."""
    text = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    if len(text) < 3 or len(text) > 40 or text in GENERIC or _NOT_A_SUBJECT.search(text):
        return ""
    return text


def eligible_groups(records: Mapping[str, Mapping[str, object]], fact_rows: Iterable[tuple[str, str, object]],
                    ) -> dict[tuple[str, str], set[str]]:
    """(field, value) -> work ids, for values shared by enough works, artists and museums.

    ``records`` are the usable publish_ready works (id -> record with artist and museum);
    ``fact_rows`` are (work id, field, value) rows from ``artwork_facts``.
    """
    raw: dict[tuple[str, str], set[str]] = {}
    for cid, field, value in fact_rows:
        if field not in FIELDS or cid not in records:
            continue
        text = normal_value(value)
        if text:
            raw.setdefault((field, text), set()).add(cid)
    best: dict[str, tuple[str, set[str]]] = {}
    for (field, text), ids in raw.items():
        artists = {str(records[i].get("artist") or "") for i in ids}
        museums = {str(records[i].get("museum") or "") for i in ids}
        if len(ids) < MIN_WORKS or len(artists) < MIN_ARTISTS or len(museums) < MIN_MUSEUMS:
            continue
        if text not in best or FIELDS.index(field) < FIELDS.index(best[text][0]):
            best[text] = (field, ids)
    return {(field, text): ids for text, (field, ids) in best.items()}


def choose_groups(eligible: Mapping[tuple[str, str], object], *, count: int, rng: random.Random,
                  max_per_field: int, used: set[tuple[str, str]] = frozenset()) -> list[tuple[str, str]]:
    """``count`` groups in a seeded random order, skipping ``used`` ones, at most
    ``max_per_field`` from one field so one kind of fact does not fill the night."""
    keys = sorted(k for k in eligible if k not in used)
    rng.shuffle(keys)
    chosen: list[tuple[str, str]] = []
    per_field: Counter[str] = Counter()
    for key in keys:
        if len(chosen) == count:
            break
        if per_field[key[0]] < max_per_field:
            chosen.append(key)
            per_field[key[0]] += 1
    return chosen


def group_works(ids: Iterable[str], records: Mapping[str, Mapping[str, object]], *, rng: random.Random,
                size: int = GROUP_WORKS, per_museum: int = PER_MUSEUM, per_artist: int = PER_ARTIST) -> list[str]:
    """Up to ``size`` works in a seeded random order, spread over museums and artists."""
    order: Sequence[str] = sorted(ids)
    order = list(order)
    rng.shuffle(order)
    museums: Counter[str] = Counter()
    artists: Counter[str] = Counter()
    picked: list[str] = []
    for cid in order:
        museum, artist = str(records[cid].get("museum") or ""), str(records[cid].get("artist") or "")
        if museums[museum] < per_museum and artists[artist] < per_artist:
            picked.append(cid)
            museums[museum] += 1
            artists[artist] += 1
        if len(picked) == size:
            break
    return picked


# ------------------------------------------------------------------ topics carried by specs
WORK_FIRST_CATEGORY = "work_first"
COVERAGE_CAP = 40  # library_coverage.COVERAGE_COUNT_CAP
TOPIC_PREFIX = "work_first_"


def work_first_topic(spec: Mapping[str, object], *, seed_value: str, library_works: int) -> dict:
    """The topic a work-first spec carries: the writer's title and description for viewers
    and the gate, and the shared record fact as the search term, so the Studio's own topic
    check (unchanged) finds evidence in the records. Measured 2026-12-16: 9 of the 10 promoted
    round 2 specs pass it; a spec that does not fails the nightly Studio build, not the queue."""
    pinned = list(spec.get("pinned_ids") or [])  # type: ignore[arg-type]
    written = spec.get("topic") if isinstance(spec.get("topic"), Mapping) else {}
    return {
        "topic_id": f"{TOPIC_PREFIX}{spec['key']}",
        "title_en": str(written.get("title_en") or ""),  # type: ignore[union-attr]
        "description_en": str(written.get("description_en") or ""),  # type: ignore[union-attr]
        "category": WORK_FIRST_CATEGORY,
        "series_id": WORK_FIRST_CATEGORY,
        "selection_criteria": {"search_queries": [seed_value], "min_works": len(pinned), "target_works": len(pinned)},
        "verification_status": "verified_ready",
        # Coverage means library works for the topic, as for pool topics: the seed group's.
        "library_coverage": min(library_works, COVERAGE_CAP),
        "library_coverage_total": min(library_works, COVERAGE_CAP),
    }


def embedded_topics(specs: Iterable[Mapping[str, object]]) -> list[dict]:
    """Topics carried by work-first specs (the topic pool has none of them)."""
    out = []
    for spec in specs:
        topic = spec.get("topic")
        topic_id = str(spec.get("topic_id") or "")
        if (isinstance(topic, Mapping) and topic_id == f"{TOPIC_PREFIX}{spec.get('key')}"
                and str(topic.get("topic_id") or "") == topic_id
                and topic.get("category") == WORK_FIRST_CATEGORY):
            out.append(dict(topic))
    return out
