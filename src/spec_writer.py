"""Claude spec writer: briefs for Claude-written curated specs, and the code floor they must pass.

Design: docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md (owner decisions
2026-12-14: captions, research and copy come from the owner's Claude subscription, not Gemini).

Pure helpers only (no network, no model): topic picking with the autopilot's own rotation,
brief building from publish_ready candidates and ``artwork_facts``, and the deterministic check
a draft spec must pass before the Opus review and before the autopilot sees it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from src.autonomous_gate import (
    GateContext,
    rights_failures,
    repetition_failures,
    text_failures,
    topic_terms,
)
from src.autopilot import next_topic, topic_artist, topic_lane, with_house_credits
from src.library_coverage import PACKAGE_WORKS, rotation_eligible

# Facts worth giving the writer; the rest (keywords, bibliography) is noise for a caption.
FACT_FIELDS = (
    "description", "depicts", "subject", "theme", "genre", "style", "school", "cultural_attribution",
    "provenance", "exhibition_history", "artist_display_original", "producer:painter", "iconclass",
)
FACT_VALUE_CHARS = 600
FACTS_PER_FIELD = 4
CANDIDATES_PER_BRIEF = 16
MIN_WORKS = PACKAGE_WORKS  # cover + 5 inner works, as the Studio carousel
MAX_WORKS = 9
ARTWORK_FIELDS = (
    "canonical_id", "title", "artist", "date", "medium", "museum", "museum_record_url", "image_url",
    "classification", "culture", "style_or_period", "curatorial_tier", "inclusion_reason_en",
)


def pick_topics(state: Mapping[str, Any], pool: Sequence[Mapping[str, Any]], *, count: int,
                curated: Sequence[Mapping[str, Any]], rotation: Sequence[str],
                lane_topics: Mapping[str, Sequence[str]] | None, now: datetime,
                exclude: set[str] = frozenset()) -> list[Mapping[str, Any]]:
    """The next ``count`` topics the autopilot rotation would take, skipping pending specs.

    Each pick advances a copy of the rotation state (lane and artist), so the batch keeps the
    same lane alternation the autopilot keeps one package at a time.
    """
    taken = set(exclude) | {str(s.get("topic_id")) for s in curated}
    sim = {**state, "done": dict(state.get("done") or {})}
    picked: list[Mapping[str, Any]] = []
    while len(picked) < count:
        remaining = [t for t in pool if str(t.get("topic_id")) not in taken]
        topic, _ = next_topic(sim, remaining, curated=(), rotation=rotation, lane_topics=lane_topics, now=now)
        if topic is None:
            break
        picked.append(topic)
        taken.add(str(topic["topic_id"]))
        sim["last_series"] = topic_lane(topic, lane_topics)
        sim["last_artist"] = topic_artist(topic)
    return picked


def compact_facts(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Fact rows for one work: chosen fields, a few values each, long values cut."""
    out: list[dict[str, str]] = []
    per_field: dict[str, int] = {}
    for row in rows:
        field = str(row.get("field"))
        if field not in FACT_FIELDS or per_field.get(field, 0) >= FACTS_PER_FIELD:
            continue
        per_field[field] = per_field.get(field, 0) + 1
        value = str(row.get("value") or "").strip()
        out.append({"field": field, "value": value[:FACT_VALUE_CHARS],
                    "source": str(row.get("source") or ""), "source_ref": str(row.get("source_ref") or "")})
    return out


def artwork_card(art: Mapping[str, Any], facts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    card = {k: str(art.get(k) or "") for k in ARTWORK_FIELDS}
    card["canonical_id"] = str(art.get("canonical_id") or art.get("id"))
    card["museum_record_url"] = str(art.get("museum_record_url") or art.get("artwork_url") or art.get("source_url") or "")
    card["facts"] = compact_facts(facts)
    return card


def build_brief(topic: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]],
                facts_for: Callable[[str], Sequence[Mapping[str, Any]]], *, research_brief: str = "",
                blocked_ids: set[str] = frozenset()) -> dict[str, Any]:
    # Works the gate would reject (repeat, queue, licence) never reach the writer.
    usable = [a for a in candidates if str(a.get("canonical_id") or a.get("id")) not in blocked_ids
              and not rights_failures([a])]
    cards = [artwork_card(a, facts_for(str(a.get("canonical_id") or a.get("id"))))
             for a in usable[:CANDIDATES_PER_BRIEF]]
    return {
        "topic": {k: topic.get(k) for k in ("topic_id", "title_en", "category", "series_id", "description_en",
                                             "selection_criteria")},
        "cover_terms": topic_terms(topic),
        "research_brief": research_brief,
        "works_to_pick": [MIN_WORKS, MAX_WORKS],
        "candidates": cards,
    }


def spec_manifest(spec: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]],
                  topic: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """The package fields the gate reads, built from a draft spec and library records."""
    ids = [str(i) for i in spec.get("pinned_ids") or []]
    missing = [i for i in ids if i not in records]
    failures = [f"pinned_not_publish_ready:{i}" for i in missing]
    if not MIN_WORKS <= len(ids) <= MAX_WORKS:
        failures.append(f"work_count:{len(ids)}")
    if len(set(ids)) != len(ids):
        failures.append("pinned_duplicate")
    if failures:
        return None, failures
    cover, *inner = [records[i] for i in ids]
    copy = spec.get("copy") or {}
    caption = with_house_credits(str(copy.get("caption") or ""), cover, inner)
    return {"cover_artwork": cover, "artworks": inner, "caption": caption, "topic": dict(topic),
            "cover_design": {"headline": str(copy.get("headline") or ""), "kicker": str(copy.get("cover_kicker") or "")},
            "theme_title": str(copy.get("headline") or "")}, []


REQUIRED_KEYS = ("key", "topic_id", "pinned_ids", "copy", "verified", "copy_record")


def check_spec(spec: Mapping[str, Any], *, records: Mapping[str, Mapping[str, Any]],
               pool_by_id: Mapping[str, Mapping[str, Any]], ctx: GateContext,
               taken_topics: set[str] = frozenset()) -> list[str]:
    """Code floor for a draft spec: the autopilot gate's text, rights and repetition checks."""
    failures = [f"missing_field:{k}" for k in REQUIRED_KEYS if not spec.get(k)]
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*-\d\d", str(spec.get("key") or "")):
        failures.append("key_format")
    copy = spec.get("copy") or {}
    for field in ("headline", "cover_kicker", "caption"):
        if not str(copy.get(field) or "").strip():
            failures.append(f"missing_copy:{field}")
    for index, source in enumerate(spec.get("sources") or []):
        if not (isinstance(source, Mapping) and str(source.get("claim") or "").strip()
                and str(source.get("url") or "").startswith(("http://", "https://"))):
            failures.append(f"sources_malformed:{index}")
    topic = pool_by_id.get(str(spec.get("topic_id")))
    if topic is None or not rotation_eligible(topic):
        failures.append("topic_not_eligible")
    elif str(spec.get("topic_id")) in taken_topics:
        failures.append("topic_already_used")
    if failures:
        return failures
    manifest, failures = spec_manifest(spec, records, topic)
    if manifest is None:
        return failures
    artworks = [manifest["cover_artwork"], *manifest["artworks"]]
    failures += text_failures(manifest, ctx)
    failures += rights_failures(artworks)
    failures += repetition_failures(manifest, ctx)
    terms = topic_terms(topic)
    cover_text = f"{manifest['cover_design']['headline']} {manifest['cover_design']['kicker']}".casefold()
    if terms and not any(t.casefold() in cover_text for t in terms):
        failures.append("topic_term_not_on_cover")
    if "#" not in manifest["caption"]:
        failures.append("hashtags_missing")
    return failures
