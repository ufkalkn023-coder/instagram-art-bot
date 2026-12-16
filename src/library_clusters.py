"""Library-first topic ideas (owner rule 2026-12-11, the reverse direction).

Instead of starting from a YouTube episode and hoping the library has works for it, start
from what the publish_ready library holds in depth (artist clusters). Since 2026-12-14 a
cluster needs no archive videos (owner decision); when the YouTube research archive covers
the artist, its sources are noted as angles and facts. The works come from the library.

Pure helpers; ``scripts/propose_library_topics.py`` wires the library DB and the archive
index (``~/Developer/youtube-archive/index.sqlite``, FTS5 tables ``video_text`` and
``chunks``).
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

MIN_CLUSTER_WORKS = 8
# Owner decision 2026-12-14: no archive video requirement. Claude writes from museum records
# and artwork_facts; archive sources are still noted on the topic when they exist.
MIN_ARCHIVE_VIDEOS = 0
MIN_CHUNK_HITS_PER_VIDEO = 3
_NOT_AN_ARTIST = re.compile(r"\b(unknown|unidentified|anonymous|various|after|workshop|circle|follower|school|co|company|studio)\b", re.I)
# Trailing honours (", R.A., O.M") would otherwise become the surname key.
_HONOURS = re.compile(r"(,\s*(R\.?A|A\.?R\.?A|P\.?R\.?A|O\.?M|K\.?B\.?E|C\.?B\.?E)\.?)+$", re.I)
_PREFIX = re.compile(r"^(attributed to|copy after|style of|manner of)\s+", re.I)
# Labels that name a place, a period or a workshop, not one artist.
_LABEL = re.compile(r"\d|\bmaster of\b|\bcentury\b|\bnorth\b|\bsouth\b|\bstyle\b|\bperiod\b", re.I)
_PLACES = frozenset({
    "india", "china", "japan", "korea", "iran", "persia", "egypt", "italy", "france", "spain", "germany",
    "netherlands", "flanders", "england", "russia", "greece", "turkey", "tibet", "nepal", "mexico", "peru",
    "syria", "iraq", "byzantine", "roman", "greek", "etruscan", "mughal", "ottoman", "safavid",
})


_PARTICLES = frozenset({"de", "van", "von", "der", "y", "la", "le", "da", "di", "del", "the", "elder", "younger"})
_SUFFIXES = frozenset({"the", "elder", "younger"})
# Generation marks ("Hans Burgkmair I", "Enoch Wood Perry, Jr") are not surnames.
_ORDINALS = frozenset({"i", "ii", "iii", "iv", "jr", "sr"})


def clean_artist(name: str) -> str:
    """'Attributed to Hokusai (Japanese, 1760-1849)' -> 'Hokusai'; '' when not one artist."""
    text = _PREFIX.sub("", str(name or "").strip())
    text = re.split(r"[(;|\n]", text)[0].strip(" ,.")
    text = _HONOURS.sub("", text).strip(" ,.")
    if not text or _NOT_AN_ARTIST.search(text) or _LABEL.search(text) or len(text) < 3:
        return ""
    if text.lower() in _PLACES or text.split(",")[0].strip().lower() in _PLACES:
        return ""
    return re.sub(r"\s+", " ", text)


def artist_key(name: str) -> str:
    """Surname key, accents removed: 'Francisco José de Goya y Lucientes' and 'Francisco Goya' differ,
    so the key is the longest token that is not a particle."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    tokens = [t for t in re.findall(r"[a-z]+", plain) if t not in _PARTICLES and t not in _ORDINALS]
    return tokens[-1] if tokens else ""


def artist_clusters(rows: Iterable[Mapping[str, Any]], *, min_works: int = MIN_CLUSTER_WORKS) -> list[dict[str, Any]]:
    """Artists with at least ``min_works`` publish_ready works, largest first."""
    counts: Counter[str] = Counter()
    names: dict[str, Counter[str]] = {}
    for row in rows:
        name = clean_artist(str(row.get("artist") or row.get("artist_name") or ""))
        key = artist_key(name) if name else ""
        if not key:
            continue
        counts[key] += 1
        names.setdefault(key, Counter())[name] += 1
    clusters = [{"key": key, "artist": names[key].most_common(1)[0][0], "works": n}
                for key, n in counts.items() if n >= min_works]
    return sorted(clusters, key=lambda c: (-c["works"], c["key"]))


def _fts_phrase(text: str) -> str:
    return '"' + text.replace('"', " ") + '"'


def search_phrase(artist: str, key: str) -> str:
    """Full name for multi-word names ('Alfred Jacob Miller', not every 'Miller'); the
    single name for mononyms ('Raphael', 'Canaletto')."""
    words = [w for w in re.findall(r"[^\W\d_]+", artist) if w.lower() not in _SUFFIXES]
    if len(words) <= 1:
        return key
    # Last two name words: 'Jacob Miller', 'Auguste Renoir', 'Rijn' style keys stay exact.
    return " ".join(words[-2:])


def archive_depth(conn: sqlite3.Connection, artist: str, key: str) -> dict[str, Any]:
    """Archive videos that treat the artist in depth: named in title/tags/description, or
    mentioned in at least ``MIN_CHUNK_HITS_PER_VIDEO`` transcript chunks."""
    phrase = _fts_phrase(search_phrase(artist, key))
    chunk_hits = Counter(row[0] for row in conn.execute(
        "SELECT video_id FROM chunks WHERE chunks MATCH ?", (phrase,)))
    # Titles say "Degas and the dance", not "Edgar Degas": the single name counts there when
    # the video's transcript names the full artist at least once (so not every "Miller").
    named = {row[0]: row[1] for row in conn.execute(
        "SELECT v.id, v.title FROM video_text t JOIN videos v ON v.id = t.video_id WHERE video_text MATCH ?",
        (_fts_phrase(key),)) if row[0] in chunk_hits or phrase == _fts_phrase(key)}
    deep = set(named) | {vid for vid, n in chunk_hits.items() if n >= MIN_CHUNK_HITS_PER_VIDEO}
    titles = dict(named)
    missing = [vid for vid in deep if vid not in titles]
    if missing:
        marks = ",".join("?" * len(missing))
        titles.update(dict(conn.execute(f"SELECT id, title FROM videos WHERE id IN ({marks})", missing)))
    ranked = sorted(deep, key=lambda vid: (-(chunk_hits.get(vid, 0) + (5 if vid in named else 0)), vid))
    return {"artist": artist, "videos": len(deep), "mentions": sum(chunk_hits.values()),
            "sources": [{"video_id": vid, "title": titles.get(vid, ""), "chunk_hits": chunk_hits.get(vid, 0)}
                        for vid in ranked[:6]]}


def topic_artist_key(topic: Mapping[str, Any]) -> str:
    artist = str((topic.get("selection_criteria") or {}).get("artist") or "")
    return artist_key(clean_artist(artist) or artist) if artist else ""


def pool_artist_keys(pool: Sequence[Mapping[str, Any]]) -> set[str]:
    return {key for key in (topic_artist_key(t) for t in pool) if key}


def cluster_note(cluster: Mapping[str, Any], depth: Mapping[str, Any]) -> dict[str, Any]:
    return {"key": cluster["key"], "works": int(cluster["works"]), "archive_videos": int(depth.get("videos") or 0),
            "archive_sources": list(depth.get("sources") or [])}


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")


def build_cluster_topic(cluster: Mapping[str, Any], depth: Mapping[str, Any]) -> dict[str, Any]:
    """A pool topic for an artist cluster; ``needs_research`` until its coverage is measured."""
    artist = str(cluster["artist"])
    surname = artist.split()[-1]
    return {
        "topic_id": f"library_artist_{_slug(artist)}",
        "title_en": f"{artist} in Focus",
        "title_tr": f"{artist} odağında",
        "category": "artist_focus",
        "format_type": "B",
        "description_en": f"Public-domain works by {artist} from the Artfolio library.",
        "description_tr": f"Artfolio kütüphanesindeki {artist} eserleri.",
        "selection_criteria": {"search_queries": [artist, surname], "min_works": 4, "target_works": 6,
                               "artist": artist},
        "potential_sources": ["met", "nga", "cleveland", "aic", "rijksmuseum"],
        "cover_family": "artist_feature",
        "palette": "warm_ivory",
        "estimated_slides": 7,
        "score_breakdown": {"curiosity": 13, "thematic_link": 18, "visual_appeal": 13, "originality": 8,
                            "save_potential": 8, "share_potential": 8, "source_reliability": 12,
                            "completeness": 5},
        "editorial_score": 85,
        "verification_status": "needs_research",
        "cover_terms": [surname],
        "origin": "library_cluster",
        # The archive is a source of angles and facts only, never of works.
        "library_cluster": cluster_note(cluster, depth),
    }


def propose_topics(clusters: Sequence[Mapping[str, Any]], depth_fn: Callable[[str, str], Mapping[str, Any]],
                   pool: Sequence[Mapping[str, Any]], *, min_videos: int = MIN_ARCHIVE_VIDEOS,
                   limit: int | None = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """(new topics, notes for existing topics by id, review rows).

    A deep cluster the pool already has a non-series topic for is not duplicated: that
    topic gets the ``library_cluster`` note (archive sources) so its coverage is measured.
    """
    existing_ids = {str(t.get("topic_id")) for t in pool}
    by_key: dict[str, list[str]] = {}
    for topic in pool:
        key = topic_artist_key(topic)
        if key and not topic.get("series_id"):
            by_key.setdefault(key, []).append(str(topic["topic_id"]))
    in_pool = pool_artist_keys(pool)
    topics: list[dict[str, Any]] = []
    notes: dict[str, dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    for cluster in clusters:
        depth = depth_fn(str(cluster["artist"]), str(cluster["key"]))
        row = {"artist": cluster["artist"], "works": cluster["works"], "archive_videos": depth.get("videos", 0)}
        if int(depth.get("videos") or 0) < min_videos:
            rows.append({**row, "decision": "archive_too_thin"})
            continue
        if cluster["key"] in in_pool:
            for topic_id in by_key.get(cluster["key"], []):
                notes[topic_id] = cluster_note(cluster, depth)
            rows.append({**row, "decision": "existing_topic_noted" if by_key.get(cluster["key"]) else "in_series",
                         "topic_ids": by_key.get(cluster["key"], [])})
            continue
        topic = build_cluster_topic(cluster, depth)
        if topic["topic_id"] in existing_ids or (limit is not None and len(topics) >= limit):
            rows.append({**row, "decision": "skipped_duplicate_or_limit"})
            continue
        topics.append(topic)
        rows.append({**row, "decision": "proposed", "topic_id": topic["topic_id"]})
    return topics, notes, rows
