"""Persistent editorial memory and semantic anti-repetition for ARTFOLIO V2 carousels."""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_EDITORIAL_MEMORY_PATH = Path("data/editorial_memory.json")
DEFAULT_SIMILARITY_THRESHOLD = 0.65
DEFAULT_ARTWORK_COOLDOWN_DAYS = 90

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "them",
        "these",
        "this",
        "those",
        "through",
        "to",
        "under",
        "up",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "across",
        "about",
        "between",
        "within",
        "without",
        "art",
        "artwork",
        "artworks",
        "painting",
        "paintings",
        "work",
        "works",
        "picture",
        "pictures",
        "canvas",
        "canvases",
        "artist",
        "artists",
        "painter",
        "painters",
        "painted",
        "captured",
        "depicted",
        "inside",
        "world",
    }
)

_CONCEPT_SYNONYMS: dict[str, str] = {
    "alone": "solitude",
    "lonely": "solitude",
    "loneliness": "solitude",
    "solitary": "solitude",
    "isolation": "solitude",
    "isolated": "solitude",
    "nocturne": "night",
    "nocturnes": "night",
    "midnight": "night",
    "moonlight": "moon",
    "moonlit": "moon",
    "lunar": "moon",
    "dusk": "evening",
    "twilight": "evening",
    "sunset": "evening",
    "rainy": "rain",
    "rainfall": "rain",
    "drizzle": "rain",
    "stormy": "storm",
    "tempest": "storm",
    "snowy": "snow",
    "snowfall": "snow",
    "wintertime": "winter",
    "ocean": "sea",
    "seascape": "sea",
    "seascapes": "sea",
    "maritime": "sea",
    "coastal": "coast",
    "shoreline": "coast",
    "floral": "flower",
    "flowers": "flower",
    "blossom": "flower",
    "blossoms": "flower",
    "bouquet": "flower",
    "bouquets": "flower",
    "botanical": "flower",
    "women": "woman",
    "female": "woman",
    "reader": "read",
    "readers": "read",
    "reading": "read",
    "book": "read",
    "books": "read",
    "candle": "candlelight",
    "candles": "candlelight",
    "candlelit": "candlelight",
    "lamplight": "candlelight",
    "quiet": "stillness",
    "silent": "stillness",
    "silence": "stillness",
    "calm": "stillness",
    "serene": "stillness",
    "serenity": "stillness",
    "domestic": "interior",
    "interiors": "interior",
    "room": "interior",
    "rooms": "interior",
    "indoor": "interior",
    "window": "window",
    "windows": "window",
    "foggy": "fog",
    "mist": "fog",
    "misty": "fog",
    "haze": "fog",
    "street": "city",
    "streets": "city",
    "urban": "city",
    "boulevard": "city",
    "boulevards": "city",
    "grief": "sorrow",
    "mourning": "sorrow",
    "melancholy": "sorrow",
    "sadness": "sorrow",
}


def normalize_text(text: str) -> str:
    """Lowercase, strip accents, and collapse non-alphanumeric separators."""
    if isinstance(text, str):
        return _normalize_text_cached(text)
    return _normalize_text_uncached(str(text or ""))


@functools.lru_cache(maxsize=65536)
def _normalize_text_cached(text: str) -> str:
    return _normalize_text_uncached(text)


def _normalize_text_uncached(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", ascii_only.lower())).strip()


def _stem_token(token: str) -> str:
    """Lightweight deterministic English stemmer + concept normalizer."""
    if token in _CONCEPT_SYNONYMS:
        return _CONCEPT_SYNONYMS[token]
    stem = token
    if len(stem) > 5 and stem.endswith("ies"):
        stem = stem[:-3] + "y"
    elif len(stem) > 5 and stem.endswith("ing"):
        stem = stem[:-3]
    elif len(stem) > 4 and stem.endswith("ed"):
        stem = stem[:-2]
    elif len(stem) > 4 and stem.endswith("es"):
        stem = stem[:-2]
    elif len(stem) > 3 and stem.endswith("s") and not stem.endswith("ss"):
        stem = stem[:-1]
    return _CONCEPT_SYNONYMS.get(stem, stem)


def extract_semantic_tokens(text: str) -> set[str]:
    """Extract normalized, stemmed key concepts from a title or description.

    Story similarity compares every draft with every other one, so the same
    texts arrive many times; the cached frozenset is copied so callers keep
    a mutable set of their own.
    """
    return set(_semantic_tokens_cached(normalize_text(text)))


@functools.lru_cache(maxsize=65536)
def _semantic_tokens_cached(normalized: str) -> frozenset[str]:
    tokens = normalized.split()
    concepts: set[str] = set()
    for token in tokens:
        if len(token) < 2:
            continue
        if token in _STOP_WORDS:
            continue
        stemmed = _stem_token(token)
        if stemmed and stemmed not in _STOP_WORDS:
            concepts.add(stemmed)
    return frozenset(concepts)


def compute_semantic_similarity(text_a: str, text_b: str) -> float:
    """Compute bounded semantic similarity combining Jaccard and key-concept overlap."""
    tokens_a = extract_semantic_tokens(text_a)
    tokens_b = extract_semantic_tokens(text_b)
    if not tokens_a or not tokens_b:
        return 0.0
    shared = tokens_a & tokens_b
    if not shared:
        return 0.0
    union = tokens_a | tokens_b
    jaccard = len(shared) / len(union)
    smaller = min(len(tokens_a), len(tokens_b))
    concept_overlap = len(shared) / smaller if smaller else 0.0
    # Blend Jaccard with key-concept overlap when at least 2 core concepts match
    if len(shared) >= 2:
        score = max(jaccard, 0.5 * jaccard + 0.5 * concept_overlap)
    else:
        score = jaccard
    return round(min(1.0, score), 4)


def _parse_iso_timestamp(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class RepetitionReport:
    blocked: bool
    exact_duplicate: bool
    semantic_duplicate: bool
    max_similarity: float
    similar_entries: tuple[dict[str, Any], ...] = ()
    artwork_conflicts: tuple[dict[str, Any], ...] = ()
    artwork_reuses_allowed: tuple[dict[str, Any], ...] = ()
    visual_warnings: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocked": self.blocked,
            "exact_duplicate": self.exact_duplicate,
            "semantic_duplicate": self.semantic_duplicate,
            "max_similarity": self.max_similarity,
            "similar_entries": list(self.similar_entries),
            "artwork_conflicts": list(self.artwork_conflicts),
            "artwork_reuses_allowed": list(self.artwork_reuses_allowed),
            "visual_warnings": list(self.visual_warnings),
            "reasons": list(self.reasons),
        }


def _candidate_titles(item: Mapping[str, Any]) -> list[str]:
    titles: list[str] = []
    primary = str(item.get("title_en") or "").strip()
    if primary:
        titles.append(primary)
    for alt in item.get("alt_titles") or ():
        alt_clean = str(alt or "").strip()
        if alt_clean:
            titles.append(alt_clean)
    return titles


def check_repetition(
    topic: Mapping[str, Any],
    artwork_ids: Sequence[str],
    memory_entries: Sequence[Mapping[str, Any]],
    *,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    artwork_cooldown_days: int = DEFAULT_ARTWORK_COOLDOWN_DAYS,
    reference_time: datetime | None = None,
) -> RepetitionReport:
    """Check exact/semantic topic repetition, artwork reuse policy, and visual diversity."""
    now = reference_time or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    topic_id = str(topic.get("topic_id") or "").strip().lower()
    topic_titles = _candidate_titles(topic)
    norm_topic_titles = {normalize_text(t) for t in topic_titles if normalize_text(t)}
    topic_category = str(topic.get("category") or "").strip().lower()
    topic_cover = str(topic.get("cover_family") or "").strip().lower()
    topic_palette = str(topic.get("palette") or "").strip().lower()

    exact_duplicate = False
    semantic_duplicate = False
    max_similarity = 0.0
    similar_entries: list[dict[str, Any]] = []
    artwork_conflicts: list[dict[str, Any]] = []
    artwork_reuses_allowed: list[dict[str, Any]] = []
    visual_warnings: list[str] = []
    reasons: list[str] = []

    requested_ids = {str(aid).strip() for aid in artwork_ids if str(aid or "").strip()}
    similarity_by_index: dict[int, float] = {}

    for idx, entry in enumerate(memory_entries):
        entry_id = str(entry.get("topic_id") or "").strip().lower()
        entry_titles = _candidate_titles(entry)
        norm_entry_titles = {normalize_text(t) for t in entry_titles if normalize_text(t)}

        if topic_id and entry_id and topic_id == entry_id:
            exact_duplicate = True
            reasons.append(f"exact_topic_id_match:{entry_id}")

        if norm_topic_titles and norm_entry_titles and (norm_topic_titles & norm_entry_titles):
            exact_duplicate = True
            reasons.append(f"exact_title_match:{entry.get('title_en', '')}")

        best_pair_sim = 0.0
        for t_title in topic_titles:
            for e_title in entry_titles:
                sim = compute_semantic_similarity(t_title, e_title)
                if sim > best_pair_sim:
                    best_pair_sim = sim

        similarity_by_index[idx] = best_pair_sim
        if best_pair_sim > max_similarity:
            max_similarity = best_pair_sim

        if best_pair_sim >= similarity_threshold:
            semantic_duplicate = True
            similar_entries.append(
                {
                    "topic_id": entry.get("topic_id", ""),
                    "title_en": entry.get("title_en", ""),
                    "similarity": best_pair_sim,
                }
            )

    if semantic_duplicate:
        reasons.append(f"semantic_similarity_exceeded:{max_similarity:.2f}")

    # Artwork reuse check: allowed only in a genuinely distinct editorial context after cooldown
    cooldown_delta = timedelta(days=max(0, artwork_cooldown_days))
    for idx, entry in enumerate(memory_entries):
        entry_artworks = {
            str(aid).strip() for aid in (entry.get("artwork_ids") or ()) if str(aid or "").strip()
        }
        overlap = sorted(requested_ids & entry_artworks)
        if not overlap:
            continue

        entry_id = str(entry.get("topic_id") or "").strip().lower()
        entry_category = str(entry.get("category") or "").strip().lower()
        entry_sim = similarity_by_index.get(idx, 0.0)
        published_dt = _parse_iso_timestamp(entry.get("published_at"))

        same_context = (
            (bool(topic_id) and topic_id == entry_id)
            or (bool(topic_category) and topic_category == entry_category)
            or entry_sim >= 0.45
        )
        within_cooldown = published_dt is None or (now - published_dt) < cooldown_delta

        for aid in overlap:
            if same_context:
                artwork_conflicts.append(
                    {
                        "artwork_id": aid,
                        "previous_topic_id": entry.get("topic_id", ""),
                        "previous_title_en": entry.get("title_en", ""),
                        "reason": "same_or_similar_editorial_context",
                    }
                )
            elif within_cooldown:
                artwork_conflicts.append(
                    {
                        "artwork_id": aid,
                        "previous_topic_id": entry.get("topic_id", ""),
                        "previous_title_en": entry.get("title_en", ""),
                        "reason": "within_artwork_cooldown",
                    }
                )
            else:
                artwork_reuses_allowed.append(
                    {
                        "artwork_id": aid,
                        "previous_topic_id": entry.get("topic_id", ""),
                        "previous_title_en": entry.get("title_en", ""),
                        "reason": "distinct_context_after_cooldown",
                    }
                )

    if artwork_conflicts:
        reasons.append(f"artwork_reuse_blocked:{len(artwork_conflicts)}")

    # Recent visual diversity check (compare against most recent entry)
    if memory_entries:
        ordered = sorted(
            enumerate(memory_entries),
            key=lambda pair: (
                _parse_iso_timestamp(pair[1].get("published_at"))
                or datetime.min.replace(tzinfo=timezone.utc),
                pair[0],
            ),
        )
        latest = ordered[-1][1]
        latest_cover = str(latest.get("cover_family") or "").strip().lower()
        latest_palette = str(latest.get("palette") or "").strip().lower()
        latest_category = str(latest.get("category") or "").strip().lower()

        if topic_cover and latest_cover and topic_cover == latest_cover:
            visual_warnings.append(f"consecutive_cover_family:{topic_cover}")
        if topic_palette and latest_palette and topic_palette == latest_palette:
            visual_warnings.append(f"consecutive_palette:{topic_palette}")
        if topic_category and latest_category and topic_category == latest_category:
            visual_warnings.append(f"consecutive_category:{topic_category}")

    blocked = exact_duplicate or semantic_duplicate or bool(artwork_conflicts)
    return RepetitionReport(
        blocked=blocked,
        exact_duplicate=exact_duplicate,
        semantic_duplicate=semantic_duplicate,
        max_similarity=round(max_similarity, 4),
        similar_entries=tuple(similar_entries),
        artwork_conflicts=tuple(artwork_conflicts),
        artwork_reuses_allowed=tuple(artwork_reuses_allowed),
        visual_warnings=tuple(visual_warnings),
        reasons=tuple(dict.fromkeys(reasons)),
    )


@dataclass
class EditorialMemory:
    """Persistent JSON-backed editorial memory store."""

    path: Path = field(default_factory=lambda: DEFAULT_EDITORIAL_MEMORY_PATH)
    entries: list[dict[str, Any]] = field(default_factory=list)
    # Other top-level keys (e.g. the owner's ``decisions`` log) survive load/save untouched.
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        if not self.entries and self.path.is_file():
            self.load()

    def load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            self.entries = []
            return self.entries
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            items = raw.get("entries", [])
            self.extra = {k: v for k, v in raw.items() if k not in {"version", "entries"}}
        elif isinstance(raw, list):
            items = raw
        else:
            items = []
        self.entries = [dict(item) for item in items if isinstance(item, Mapping)]
        return self.entries

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "entries": self.entries, **self.extra}
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)  # atomic: an interrupted run never leaves a half-written memory

    def record(
        self,
        *,
        topic_id: str,
        title_en: str,
        artwork_ids: Sequence[str],
        artists: Sequence[str],
        category: str,
        cover_family: str,
        palette: str,
        alt_titles: Sequence[str] = (),
        published_at: str | None = None,
        performance: Mapping[str, Any] | None = None,
        autosave: bool = True,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "topic_id": str(topic_id).strip(),
            "title_en": str(title_en).strip(),
            "alt_titles": [str(t).strip() for t in alt_titles if str(t or "").strip()],
            "artwork_ids": [str(a).strip() for a in artwork_ids if str(a or "").strip()],
            "artists": [str(a).strip() for a in artists if str(a or "").strip()],
            "category": str(category).strip(),
            "cover_family": str(cover_family).strip(),
            "palette": str(palette).strip(),
            "published_at": published_at
            or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "performance": dict(performance or {}),
        }
        self.entries.append(entry)
        if autosave:
            self.save()
        return entry

    def upsert_studio_approval(
        self,
        *,
        package_id: str,
        topic_id: str,
        title_en: str,
        artwork_ids: Sequence[str],
        artists: Sequence[str],
        category: str,
        cover_family: str,
        palette: str,
        approved_at: str,
        autosave: bool = True,
    ) -> dict[str, Any]:
        """Record a Studio-approved carousel once per package (re-approval replaces it).

        Approved packages are what will be published, so they block repetition from the
        moment of approval. ``published_at`` holds the approval time until publication;
        ``studio_package_id`` links the entry back to the Studio manifest, which stays the
        source of truth for everything else about the package.
        """
        package_id = str(package_id).strip()
        self.entries = [e for e in self.entries if e.get("studio_package_id") != package_id]
        entry = self.record(
            topic_id=topic_id,
            title_en=title_en,
            artwork_ids=artwork_ids,
            artists=artists,
            category=category,
            cover_family=cover_family,
            palette=palette,
            published_at=approved_at,
            autosave=False,
        )
        entry["studio_package_id"] = package_id
        entry["source"] = "studio_approval"
        if autosave:
            self.save()
        return entry

    def remove_studio_package(self, package_id: str, *, autosave: bool = True) -> bool:
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.get("studio_package_id") != str(package_id).strip()]
        changed = len(self.entries) != before
        if changed and autosave:
            self.save()
        return changed

    def check(
        self,
        topic: Mapping[str, Any],
        artwork_ids: Sequence[str] = (),
        *,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
        artwork_cooldown_days: int = DEFAULT_ARTWORK_COOLDOWN_DAYS,
        reference_time: datetime | None = None,
    ) -> RepetitionReport:
        return check_repetition(
            topic,
            artwork_ids,
            self.entries,
            similarity_threshold=similarity_threshold,
            artwork_cooldown_days=artwork_cooldown_days,
            reference_time=reference_time,
        )
