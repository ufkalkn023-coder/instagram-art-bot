"""Import the YouTube-archive series catalog into the curatorial topic pool.

``~/Developer/youtube-archive/series_catalog.md`` (outside the repo, read only) lists 14
series and 67 episodes with a status mark, CC0 candidates and a research brief per episode.
English titles, search queries and cover terms live in ``data/series_catalog_en.json``
because the catalog itself is written in Turkish.

* Episodes marked with a cross (no CC0 images) are not imported.
* An episode whose angle already exists in the pool (``merge_into``) annotates that topic
  with its series fields instead of adding a near-duplicate.
* Re-running the import updates the same topics; it never duplicates them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE = Path.home() / "Developer" / "youtube-archive"
DEFAULT_METADATA = ROOT / "data" / "series_catalog_en.json"
DEFAULT_POOL = ROOT / "data" / "curatorial_topic_pool.json"

READY, WEAK, EXCLUDED = "✅", "⚠", "✖"
_SECTION_RE = re.compile(r'^##\s+(\d+)\.\s+(.+?)\s*<a id="(\d+)-([a-z0-9-]+)"></a>\s*$')
_ROW_RE = re.compile(r"^\|\s*(\d{2})\s*\|(.*)\|\s*$")
_BRIEF_RE = re.compile(r"\[brief\]\(briefs/([a-z0-9-]+/[a-z0-9-]+\.md)\)")
_CANDIDATE_RE = re.compile(r"\b((?:met|nga|cleveland|walters|aic|cma)_\d+)\b")
SERIES_FIELDS = ("series_id", "series_title_en", "series_order", "episode", "episode_ref",
                 "research_brief", "cc0_candidates", "cover_terms", "catalog_status")


@dataclass(frozen=True)
class Episode:
    series: str
    series_order: int
    series_title_tr: str
    number: int
    title_tr: str
    status: str
    brief: str
    candidates: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.series}/{self.number:02d}"


def parse_catalog(text: str) -> list[Episode]:
    episodes: list[Episode] = []
    section: tuple[int, str, str] | None = None
    for line in text.splitlines():
        if match := _SECTION_RE.match(line.strip()):
            section = (int(match.group(1)), match.group(2).strip(), match.group(4))
            continue
        if section is None or not (row := _ROW_RE.match(line.strip())):
            continue
        cells = [c.strip() for c in row.group(2).split("|")]
        if len(cells) < 6:
            continue
        status_cell = cells[1]
        status = next((mark for mark in (READY, WEAK, EXCLUDED) if mark in status_cell), "")
        brief = _BRIEF_RE.search(row.group(2))
        if not status or not brief:
            continue
        episodes.append(Episode(
            series=section[2], series_order=section[0], series_title_tr=section[1],
            number=int(row.group(1)), title_tr=cells[0], status=status, brief=brief.group(1),
            candidates=tuple(dict.fromkeys(_CANDIDATE_RE.findall(cells[4]))),
        ))
    return episodes


def series_topic_id(episode: Episode) -> str:
    return f"series_{episode.series.replace('-', '_')}_{episode.number:02d}"


def _series_fields(episode: Episode, meta: Mapping[str, Any], series_meta: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "series_id": episode.series,
        "series_title_en": series_meta.get("title_en", ""),
        "series_order": episode.series_order,
        "episode": episode.number,
        "episode_ref": episode.key,
        "research_brief": episode.brief,
        "cc0_candidates": list(episode.candidates),
        "cover_terms": list(meta.get("cover_terms") or []),
        "catalog_status": "ready" if episode.status == READY else "weak",
        **({"cover_kicker": meta["cover_kicker"]} if meta.get("cover_kicker") else {}),
    }


def build_topic(episode: Episode, meta: Mapping[str, Any], series_meta: Mapping[str, Any]) -> dict[str, Any]:
    criteria: dict[str, Any] = {
        "search_queries": list(meta.get("queries") or []),
        "min_works": 4,
        "target_works": 6,
    }
    if meta.get("artist"):
        criteria["artist"] = meta["artist"]
    if meta.get("medium_hints"):
        criteria["medium_hints"] = list(meta["medium_hints"])
    topic = {
        "topic_id": series_topic_id(episode),
        "title_en": meta["title_en"],
        "title_tr": episode.title_tr,
        "category": series_meta.get("category", "art_movement"),
        "format_type": "B" if meta.get("artist") else "F",
        "description_en": meta.get("description_en", ""),
        "description_tr": episode.title_tr,
        "selection_criteria": criteria,
        "potential_sources": ["met", "nga", "cleveland"],
        "cover_family": series_meta.get("cover_family", "editorial_split"),
        "palette": series_meta.get("palette", "warm_ivory"),
        "estimated_slides": 7,
        # The pool's typical profile: series topics are picked by rotation, not by score,
        # so they must not outrank other pool or discovered topics.
        "score_breakdown": {"curiosity": 14, "thematic_link": 17, "visual_appeal": 13, "originality": 9,
                            "save_potential": 8, "share_potential": 8, "source_reliability": 12,
                            "completeness": 5},
        # verified_ready only after a measured publish_ready library coverage
        # (scripts/refresh_library_coverage.py); a catalog entry alone never qualifies.
        "verification_status": "needs_research",
        **_series_fields(episode, meta, series_meta),
    }
    from src.curatorial_topics import score_topic_candidate

    topic["editorial_score"] = score_topic_candidate(topic).total
    return topic


MEASURED_FIELDS = ("verification_status", "library_coverage", "library_coverage_total",
                   "library_coverage_checked_at")


def _same_selection(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return (a.get("title_en") == b.get("title_en")
            and a.get("selection_criteria") == b.get("selection_criteria"))


def merge_catalog(pool: Mapping[str, Any], episodes: list[Episode], metadata: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (new pool document, report). Pure: the caller writes the file."""
    topics = [dict(t) for t in pool.get("topics", [])]
    by_id = {t["topic_id"]: i for i, t in enumerate(topics)}
    report: dict[str, Any] = {"added": [], "updated": [], "merged": [], "excluded": [], "missing_metadata": []}
    for episode in episodes:
        if episode.status == EXCLUDED:
            report["excluded"].append(episode.key)
            continue
        meta = (metadata.get("episodes") or {}).get(episode.key)
        if not meta:
            report["missing_metadata"].append(episode.key)
            continue
        series_meta = (metadata.get("series") or {}).get(episode.series, {})
        target = meta.get("merge_into")
        if target and target in by_id:
            topic = topics[by_id[target]]
            topic.update(_series_fields(episode, meta, series_meta))
            report["merged"].append(f"{episode.key}->{target}")
            continue
        topic = build_topic(episode, meta, series_meta)
        if topic["topic_id"] in by_id:
            previous = topics[by_id[topic["topic_id"]]]
            if _same_selection(previous, topic):  # unchanged selection: the measurement still holds
                topic.update({k: previous[k] for k in MEASURED_FIELDS if k in previous})
            topics[by_id[topic["topic_id"]]] = topic
            report["updated"].append(topic["topic_id"])
        else:
            by_id[topic["topic_id"]] = len(topics)
            topics.append(topic)
            report["added"].append(topic["topic_id"])
    document = {**pool, "topics": topics, "topic_count": len(topics)}
    return document, report


def series_topics(pool_topics: list[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """Series id -> its topics in episode order (used by the autopilot rotation)."""
    out: dict[str, list[Mapping[str, Any]]] = {}
    for topic in pool_topics:
        if topic.get("series_id"):
            out.setdefault(str(topic["series_id"]), []).append(topic)
    for items in out.values():
        items.sort(key=lambda t: int(t.get("episode") or 0))
    return out


def load_metadata(path: Path = DEFAULT_METADATA) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
