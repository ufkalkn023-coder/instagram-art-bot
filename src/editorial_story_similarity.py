"""Explainable, local editorial story similarity detector for Artfolio drafts.

Compares a new post draft against recent past drafts to surface advisory warnings
when two stories repeat the same editorial claim or narrative angle, even across
different artworks. Reuses Artfolio's existing normalization, semantic tokenization,
and motif definitions without blocking publication or calling external services.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.artwork_metadata import normalize_artist_identity
from src.curatorial_topics import CAROUSEL_FORMATS
from src.editorial_memory import (
    compute_semantic_similarity,
    extract_semantic_tokens,
    normalize_text,
)
from src.editorial_repetition import MOTIFS
from src.models import normalize_artwork_id

DEFAULT_WARNING_THRESHOLD = 0.45
DEFAULT_HIGH_WARNING_THRESHOLD = 0.68
DEFAULT_TOP_K = 5
MIN_SHARED_STORY_CONCEPTS = 2

# Discourse and editorial framing words that recur across unrelated stories.
_EDITORIAL_STOP_WORDS: frozenset[str] = frozenset(
    {
        "actually",
        "after",
        "all",
        "also",
        "always",
        "around",
        "artistic",
        "became",
        "become",
        "becomes",
        "before",
        "behind",
        "being",
        "between",
        "beyond",
        "both",
        "but",
        "can",
        "century",
        "centuries",
        "closer",
        "collection",
        "could",
        "detail",
        "details",
        "did",
        "do",
        "does",
        "each",
        "era",
        "even",
        "every",
        "famous",
        "few",
        "first",
        "frame",
        "frames",
        "gallery",
        "had",
        "has",
        "have",
        "her",
        "here",
        "him",
        "his",
        "historical",
        "history",
        "image",
        "images",
        "instead",
        "just",
        "less",
        "like",
        "look",
        "looked",
        "looking",
        "looks",
        "made",
        "make",
        "makes",
        "making",
        "many",
        "masterpiece",
        "masterpieces",
        "moment",
        "moments",
        "more",
        "most",
        "much",
        "museum",
        "museums",
        "never",
        "new",
        "not",
        "now",
        "often",
        "one",
        "only",
        "other",
        "out",
        "over",
        "own",
        "period",
        "piece",
        "pieces",
        "rather",
        "really",
        "same",
        "saw",
        "scene",
        "scenes",
        "see",
        "seeing",
        "seen",
        "sees",
        "she",
        "show",
        "showed",
        "showing",
        "shown",
        "shows",
        "single",
        "slide",
        "slides",
        "some",
        "stage",
        "staged",
        "staging",
        "still",
        "stories",
        "story",
        "such",
        "tell",
        "telling",
        "tells",
        "than",
        "then",
        "there",
        "they",
        "thing",
        "things",
        "three",
        "time",
        "told",
        "too",
        "turn",
        "turned",
        "turning",
        "turns",
        "two",
        "use",
        "used",
        "uses",
        "using",
        "very",
        "viewer",
        "viewers",
        "way",
        "ways",
        "we",
        "well",
        "were",
        "will",
        "would",
        "yet",
        "you",
        "your",
    }
)

# Rhetorical title scaffolding stripped before comparing title substance so two
# unrelated stories are not matched merely for sharing a headline template.
_TITLE_STYLE_WORDS: frozenset[str] = frozenset(
    {
        "actually",
        "after",
        "before",
        "behind",
        "best",
        "change",
        "changed",
        "changes",
        "changing",
        "clue",
        "clues",
        "detail",
        "details",
        "ever",
        "everyone",
        "explained",
        "five",
        "four",
        "hidden",
        "how",
        "inside",
        "known",
        "look",
        "looked",
        "looking",
        "master",
        "masters",
        "meaning",
        "never",
        "nobody",
        "notice",
        "noticed",
        "notices",
        "quiet",
        "real",
        "really",
        "reason",
        "reasons",
        "reveal",
        "revealed",
        "reveals",
        "secret",
        "secrets",
        "seven",
        "sign",
        "signs",
        "six",
        "stories",
        "story",
        "ten",
        "things",
        "three",
        "true",
        "truth",
        "two",
        "unseen",
        "untold",
        "way",
        "ways",
        "what",
        "when",
        "where",
        "who",
        "why",
    }
)

# Supplemental art-editorial concept normalization layered on top of
# src.editorial_memory.extract_semantic_tokens.
_STORY_CONCEPT_MAP: dict[str, str] = {
    "aristocratic": "wealth",
    "authority": "power",
    "buyer": "patronage",
    "chiaroscuro": "shadow",
    "commission": "patronage",
    "correspondence": "letter",
    "dark": "shadow",
    "darkness": "shadow",
    "doorway": "threshold",
    "dye": "pigment",
    "flame": "candlelight",
    "glance": "gaze",
    "hourglass": "mortality",
    "imperial": "power",
    "incomplete": "unfinished",
    "intimacy": "intimate",
    "intimate": "intimate",
    "journey": "travel",
    "labor": "labor",
    "labour": "labor",
    "lamp": "candlelight",
    "lantern": "candlelight",
    "luxury": "wealth",
    "luxurious": "wealth",
    "monarchy": "power",
    "mortal": "mortality",
    "opulence": "wealth",
    "patron": "patronage",
    "peasant": "labor",
    "pigment": "pigment",
    "propaganda": "power",
    "reflection": "mirror",
    "rely": "rely",
    "rich": "wealth",
    "ruler": "power",
    "shadow": "shadow",
    "sketch": "unfinished",
    "stare": "gaze",
    "status": "wealth",
    "tenebrism": "shadow",
    "threshold": "threshold",
    "vanitas": "mortality",
    "voyage": "travel",
    "wealth": "wealth",
    "wealthy": "wealth",
    "worker": "labor",
}

_FORMAT_ALIASES: dict[str, str] = {
    **{code.lower(): name for code, name in CAROUSEL_FORMATS.items()},
    **{name.lower(): name for name in CAROUSEL_FORMATS.values()},
    "single_study": "single_study",
    "single": "single_study",
    "thematic_selection": "thematic_selection",
    "thematic": "thematic_selection",
    "compare": "comparison",
    "diptych": "comparison",
    "question": "visual_question",
    "detail": "detail_discovery",
    "timeline": "chronological_evolution",
    "chronology": "chronological_evolution",
    "history": "historical_context",
    "artist_focus": "artist_discovery",
}

_CREDIT_LINE_RE = re.compile(r"^\s*\d+\.\s+")
_HASHTAG_RE = re.compile(r"#\w+")
_ORDINAL_OR_NUMBER_RE = re.compile(r"^\d+(?:st|nd|rd|th)?$")


@dataclass(frozen=True)
class NormalizedDraft:
    """Normalized view of a draft or legacy manifest with missing fields tolerated."""

    draft_id: str
    title: str
    topic_id: str
    category: str
    topic_text: str
    narrative_format: str
    story_summary: str
    artwork_ids: tuple[str, ...]
    artists: tuple[str, ...]
    created_at: str | None = None


@dataclass(frozen=True)
class StorySimilarityMatch:
    """Explainable similarity comparison against one past draft."""

    draft_id: str
    title: str
    similarity_score: float
    warning: bool
    warning_level: str
    match_type: str
    signal_scores: dict[str, float]
    reasons: tuple[str, ...]
    shared_concepts: tuple[str, ...]
    shared_motifs: tuple[str, ...]
    shared_artwork_ids: tuple[str, ...]
    shared_artists: tuple[str, ...]
    same_narrative_format: bool
    suppressed_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "title": self.title,
            "similarity_score": self.similarity_score,
            "warning": self.warning,
            "warning_level": self.warning_level,
            "match_type": self.match_type,
            "signal_scores": dict(self.signal_scores),
            "reasons": list(self.reasons),
            "shared_concepts": list(self.shared_concepts),
            "shared_motifs": list(self.shared_motifs),
            "shared_artwork_ids": list(self.shared_artwork_ids),
            "shared_artists": list(self.shared_artists),
            "same_narrative_format": self.same_narrative_format,
            "suppressed_reasons": list(self.suppressed_reasons),
        }


@dataclass(frozen=True)
class StorySimilarityReport:
    """Advisory-only similarity report for a candidate editorial draft."""

    draft_id: str
    draft_title: str
    advisory_only: bool
    blocked: bool
    has_warnings: bool
    compared_count: int
    skipped_count: int
    warnings: tuple[StorySimilarityMatch, ...]
    most_similar: tuple[StorySimilarityMatch, ...]
    limitations: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "draft_title": self.draft_title,
            "advisory_only": self.advisory_only,
            "blocked": self.blocked,
            "has_warnings": self.has_warnings,
            "compared_count": self.compared_count,
            "skipped_count": self.skipped_count,
            "warnings": [item.to_dict() for item in self.warnings],
            "most_similar": [item.to_dict() for item in self.most_similar],
            "limitations": self.limitations,
        }


def _coerce_mapping(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, Mapping):
            return dumped
    return None


def _clean_str(value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return ""
    return str(value).strip()


def _dedupe_preserving_order(values: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in values:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return tuple(ordered)


def _strip_caption_credits_and_hashtags(caption: str) -> str:
    if not caption:
        return ""
    kept_lines: list[str] = []
    for line in caption.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _CREDIT_LINE_RE.match(stripped):
            break
        cleaned = _HASHTAG_RE.sub("", stripped).strip()
        if cleaned:
            kept_lines.append(cleaned)
    return " ".join(kept_lines)


def _normalize_format(value: Any) -> str:
    raw = _clean_str(value).lower().replace("-", "_").replace(" ", "_")
    if not raw:
        return ""
    return _FORMAT_ALIASES.get(raw, raw)


def _extract_artwork_id_from_item(item: Any) -> str:
    if isinstance(item, str):
        cleaned = item.strip()
        return normalize_artwork_id(cleaned) if cleaned else ""
    if not isinstance(item, Mapping):
        return ""
    for key in ("canonical_id", "artwork_id", "id"):
        raw = _clean_str(item.get(key))
        if raw:
            return normalize_artwork_id(raw)
    source = _clean_str(item.get("source")).lower()
    source_id = _clean_str(item.get("source_id"))
    if source and source_id:
        return normalize_artwork_id(f"{source}_{source_id}")
    return ""


def _extract_artwork_ids(draft: Mapping[str, Any], brief: Mapping[str, Any]) -> tuple[str, ...]:
    collected: list[str] = []
    for container in (draft, brief):
        for key in ("artwork_ids", "source_ids"):
            raw = container.get(key)
            if isinstance(raw, str):
                aid = _extract_artwork_id_from_item(raw)
                if aid:
                    collected.append(aid)
            elif isinstance(raw, Sequence):
                for item in raw:
                    aid = _extract_artwork_id_from_item(item)
                    if aid:
                        collected.append(aid)
        raw_artworks = container.get("artworks")
        if isinstance(raw_artworks, Sequence) and not isinstance(raw_artworks, (str, bytes)):
            for artwork in raw_artworks:
                aid = _extract_artwork_id_from_item(artwork)
                if aid:
                    collected.append(aid)
        cover_artwork = container.get("cover_artwork")
        if isinstance(cover_artwork, Mapping):
            aid = _extract_artwork_id_from_item(cover_artwork)
            if aid:
                collected.append(aid)
    return _dedupe_preserving_order(collected)


def _extract_artists(
    draft: Mapping[str, Any],
    topic: Mapping[str, Any],
    brief: Mapping[str, Any],
) -> tuple[str, ...]:
    collected: list[str] = []

    def add_artist(raw_value: Any) -> None:
        if isinstance(raw_value, str):
            norm = normalize_artist_identity(raw_value)
            if norm:
                collected.append(norm)
        elif isinstance(raw_value, Sequence) and not isinstance(raw_value, (str, bytes)):
            for item in raw_value:
                add_artist(item)

    for container in (draft, topic, brief):
        add_artist(container.get("artists"))
        add_artist(container.get("artist"))
        add_artist(container.get("artist_name"))

    criteria = topic.get("selection_criteria")
    if isinstance(criteria, Mapping):
        add_artist(criteria.get("artist"))
        add_artist(criteria.get("artists"))

    raw_artworks = draft.get("artworks")
    if isinstance(raw_artworks, Sequence) and not isinstance(raw_artworks, (str, bytes)):
        for artwork in raw_artworks:
            if isinstance(artwork, Mapping):
                add_artist(artwork.get("artist_name") or artwork.get("artist"))

    cover_artwork = draft.get("cover_artwork")
    if isinstance(cover_artwork, Mapping):
        add_artist(cover_artwork.get("artist_name") or cover_artwork.get("artist"))

    return _dedupe_preserving_order(collected)


def normalize_draft(raw_draft: Any, *, fallback_id: str = "draft") -> NormalizedDraft:
    """Normalize a draft, Studio manifest, EditorialBrief, or legacy entry."""
    data = _coerce_mapping(raw_draft) or {}
    topic = _coerce_mapping(data.get("topic")) or {}
    copy_bundle = _coerce_mapping(data.get("copy_bundle")) or {}
    brief = _coerce_mapping(data.get("brief")) or {}

    draft_id = (
        _clean_str(data.get("id"))
        or _clean_str(data.get("draft_id"))
        or _clean_str(data.get("package_id"))
        or _clean_str(data.get("slug"))
        or _clean_str(topic.get("topic_id"))
        or fallback_id
    )

    title = (
        _clean_str(data.get("title"))
        or _clean_str(data.get("title_en"))
        or _clean_str(copy_bundle.get("cover_headline"))
        or _clean_str(topic.get("title_en"))
        or _clean_str(topic.get("title"))
        or _clean_str(data.get("theme_title"))
        or _clean_str(brief.get("title"))
    )

    topic_id = (
        _clean_str(data.get("topic_id")).lower()
        or _clean_str(topic.get("topic_id")).lower()
    )

    category = (
        _clean_str(data.get("category")).lower()
        or _clean_str(topic.get("category")).lower()
    )

    topic_parts: list[str] = []
    for raw_part in (
        data.get("topic") if isinstance(data.get("topic"), str) else "",
        data.get("subject"),
        data.get("theme"),
        data.get("topic_title"),
        topic.get("title_en"),
        topic.get("title"),
        topic.get("description_en"),
        topic.get("description"),
    ):
        cleaned = _clean_str(raw_part)
        if cleaned and cleaned not in topic_parts:
            topic_parts.append(cleaned)
    topic_text = " ".join(topic_parts)

    narrative_format = ""
    for raw_fmt in (
        data.get("narrative_format"),
        data.get("narrative"),
        data.get("narrative_type"),
        data.get("format_type"),
        data.get("story_format"),
        data.get("editorial_format"),
        topic.get("format_type"),
        topic.get("narrative"),
        brief.get("narrative"),
    ):
        normalized_fmt = _normalize_format(raw_fmt)
        if normalized_fmt:
            narrative_format = normalized_fmt
            break

    summary_parts: list[str] = []
    for raw_part in (
        data.get("story_summary"),
        data.get("summary"),
        data.get("short_summary"),
        data.get("thesis"),
        data.get("claim"),
        data.get("angle"),
        data.get("lead"),
        data.get("comparison_rationale"),
        brief.get("angle"),
        brief.get("lead"),
        brief.get("comparison_rationale"),
        copy_bundle.get("opening_hook"),
        copy_bundle.get("narrative_paragraph"),
        copy_bundle.get("closing_question"),
        topic.get("description_en"),
        topic.get("description"),
    ):
        cleaned = _clean_str(raw_part)
        if cleaned and cleaned not in summary_parts:
            summary_parts.append(cleaned)

    raw_notes = data.get("notes") or brief.get("notes")
    if isinstance(raw_notes, Sequence) and not isinstance(raw_notes, (str, bytes)):
        for note in raw_notes:
            note_map = _coerce_mapping(note)
            if note_map and _clean_str(note_map.get("kind")) in ("", "visual_note"):
                text = _clean_str(note_map.get("text"))
                if text and text not in summary_parts:
                    summary_parts.append(text)

    if not summary_parts:
        raw_caption = _clean_str(data.get("caption"))
        if raw_caption:
            stripped_caption = _strip_caption_credits_and_hashtags(raw_caption)
            if stripped_caption:
                summary_parts.append(stripped_caption)

    # Optional curatorial inclusion reasons provide concrete claim context when
    # explicit summary text is brief.
    raw_artworks = data.get("artworks")
    if isinstance(raw_artworks, Sequence) and not isinstance(raw_artworks, (str, bytes)):
        for artwork in raw_artworks:
            if isinstance(artwork, Mapping):
                reason = _clean_str(
                    artwork.get("inclusion_reason_en") or artwork.get("inclusion_reason")
                )
                if reason and reason not in summary_parts:
                    summary_parts.append(reason)

    story_summary = " ".join(summary_parts)
    artwork_ids = _extract_artwork_ids(data, brief)
    artists = _extract_artists(data, topic, brief)
    created_at = (
        _clean_str(data.get("created_at"))
        or _clean_str(data.get("updated_at"))
        or _clean_str(data.get("published_at"))
        or None
    )

    return NormalizedDraft(
        draft_id=draft_id,
        title=title,
        topic_id=topic_id,
        category=category,
        topic_text=topic_text,
        narrative_format=narrative_format,
        story_summary=story_summary,
        artwork_ids=artwork_ids,
        artists=artists,
        created_at=created_at,
    )


def _artist_token_exclusions(artists: Sequence[str]) -> frozenset[str]:
    tokens: set[str] = set()
    for artist in artists:
        for token in normalize_text(artist).split():
            if len(token) >= 2:
                tokens.add(token)
                tokens.update(extract_semantic_tokens(token))
    return frozenset(tokens)


def _expand_stemmed(words: frozenset[str]) -> frozenset[str]:
    expanded = set(words)
    for word in words:
        expanded.update(extract_semantic_tokens(word))
    return frozenset(expanded)


_EXPANDED_EDITORIAL_STOP_WORDS: frozenset[str] = _expand_stemmed(_EDITORIAL_STOP_WORDS)
_EXPANDED_TITLE_STYLE_WORDS: frozenset[str] = _expand_stemmed(_TITLE_STYLE_WORDS)


def _extract_claim_concepts(
    text: str,
    *,
    excluded_tokens: frozenset[str] = frozenset(),
    strip_title_style: bool = False,
) -> set[str]:
    """Extract normalized editorial claim concepts using editorial_memory primitives."""
    base_tokens = extract_semantic_tokens(text)
    concepts: set[str] = set()
    for token in base_tokens:
        if _ORDINAL_OR_NUMBER_RE.match(token):
            continue
        mapped = _STORY_CONCEPT_MAP.get(token, token)
        if mapped in _EXPANDED_EDITORIAL_STOP_WORDS or token in _EXPANDED_EDITORIAL_STOP_WORDS:
            continue
        if strip_title_style and (
            mapped in _EXPANDED_TITLE_STYLE_WORDS or token in _EXPANDED_TITLE_STYLE_WORDS
        ):
            continue
        if mapped in excluded_tokens or token in excluded_tokens:
            continue
        if len(mapped) < 3:
            continue
        concepts.add(mapped)
    return concepts


def _extract_concept_bigrams(
    text: str,
    *,
    excluded_tokens: frozenset[str] = frozenset(),
) -> set[tuple[str, str]]:
    """Extract ordered concept bigrams from claim text to reward shared ideas."""
    ordered: list[str] = []
    for raw_token in normalize_text(text).split():
        if len(raw_token) < 3 or _ORDINAL_OR_NUMBER_RE.match(raw_token):
            continue
        extracted = extract_semantic_tokens(raw_token)
        if not extracted:
            continue
        token = next(iter(extracted))
        mapped = _STORY_CONCEPT_MAP.get(token, token)
        if mapped in _EXPANDED_EDITORIAL_STOP_WORDS or mapped in excluded_tokens:
            continue
        ordered.append(mapped)
    return {(ordered[i], ordered[i + 1]) for i in range(len(ordered) - 1)}


def _concept_set_similarity(concepts_a: set[str], concepts_b: set[str]) -> float:
    """Compute bounded similarity over concept sets using editorial_memory's formula."""
    if not concepts_a or not concepts_b:
        return 0.0
    shared = concepts_a & concepts_b
    if not shared:
        return 0.0
    # Delegate canonical text-level similarity to editorial_memory when sets are non-empty,
    # keeping exact control over excluded artist/template tokens.
    score = compute_semantic_similarity(" ".join(sorted(concepts_a)), " ".join(sorted(concepts_b)))
    if len(shared) == 1:
        # Single accidental shared concept should not score high on short texts.
        return round(min(score, 0.22), 4)
    return round(min(1.0, score), 4)


def _detect_shared_motifs(text_a: str, text_b: str) -> tuple[str, ...]:
    """Reuse MOTIFS from src.editorial_repetition to identify recurring visual motifs."""
    words_a = set(normalize_text(text_a).split()) | extract_semantic_tokens(text_a)
    words_b = set(normalize_text(text_b).split()) | extract_semantic_tokens(text_b)
    shared_motifs: list[str] = []
    for motif_name, motif_terms in MOTIFS.items():
        if len(words_a & motif_terms) >= 2 and len(words_b & motif_terms) >= 2:
            shared_motifs.append(motif_name)
    return tuple(shared_motifs)


def _overlap_ratio(items_a: Sequence[str], items_b: Sequence[str]) -> float:
    set_a, set_b = set(items_a), set(items_b)
    if not set_a or not set_b:
        return 0.0
    shared = set_a & set_b
    if not shared:
        return 0.0
    return round(len(shared) / min(len(set_a), len(set_b)), 4)


def _has_superficial_title_style_similarity(title_a: str, title_b: str) -> bool:
    """Detect when two titles share headline phrasing/template words without substance."""
    raw_a = set(normalize_text(title_a).split())
    raw_b = set(normalize_text(title_b).split())
    if not raw_a or not raw_b:
        return False
    shared_raw = raw_a & raw_b
    if len(shared_raw) < 3:
        return False
    raw_jaccard = len(shared_raw) / len(raw_a | raw_b)
    return raw_jaccard >= 0.35


def compare_drafts(
    candidate: NormalizedDraft,
    past: NormalizedDraft,
    *,
    warning_threshold: float = DEFAULT_WARNING_THRESHOLD,
    high_warning_threshold: float = DEFAULT_HIGH_WARNING_THRESHOLD,
) -> StorySimilarityMatch:
    """Compare one candidate draft against one past draft with concrete reasons."""
    excluded_artists = _artist_token_exclusions((*candidate.artists, *past.artists))

    story_a = _extract_claim_concepts(candidate.story_summary, excluded_tokens=excluded_artists)
    story_b = _extract_claim_concepts(past.story_summary, excluded_tokens=excluded_artists)
    shared_story = sorted(story_a & story_b)
    story_score = _concept_set_similarity(story_a, story_b)

    bigrams_a = _extract_concept_bigrams(candidate.story_summary, excluded_tokens=excluded_artists)
    bigrams_b = _extract_concept_bigrams(past.story_summary, excluded_tokens=excluded_artists)
    shared_bigrams = sorted(bigrams_a & bigrams_b)
    if shared_bigrams and len(shared_story) >= MIN_SHARED_STORY_CONCEPTS:
        story_score = round(min(1.0, story_score + min(0.10, 0.05 * len(shared_bigrams))), 4)

    topic_a = _extract_claim_concepts(candidate.topic_text, excluded_tokens=excluded_artists)
    topic_b = _extract_claim_concepts(past.topic_text, excluded_tokens=excluded_artists)
    shared_topic = sorted(topic_a & topic_b)
    exact_topic_id = bool(
        candidate.topic_id and past.topic_id and candidate.topic_id == past.topic_id
    )
    if exact_topic_id:
        topic_score = 1.0
    elif topic_a and topic_b:
        topic_score = _concept_set_similarity(topic_a, topic_b)
    elif candidate.category and past.category and candidate.category == past.category:
        # Broad category alone is a weak structural signal, never a full topic match.
        topic_score = 0.20
    else:
        topic_score = 0.0

    title_a = _extract_claim_concepts(
        candidate.title,
        excluded_tokens=excluded_artists,
        strip_title_style=True,
    )
    title_b = _extract_claim_concepts(
        past.title,
        excluded_tokens=excluded_artists,
        strip_title_style=True,
    )
    shared_title = sorted(title_a & title_b)
    title_substance_score = _concept_set_similarity(title_a, title_b)

    same_format = bool(
        candidate.narrative_format
        and past.narrative_format
        and candidate.narrative_format == past.narrative_format
    )
    format_score = 1.0 if same_format else 0.0

    shared_motifs = _detect_shared_motifs(
        f"{candidate.title} {candidate.topic_text} {candidate.story_summary}",
        f"{past.title} {past.topic_text} {past.story_summary}",
    )
    motif_score = round(min(1.0, 0.5 * len(shared_motifs)), 4)

    shared_artworks = tuple(sorted(set(candidate.artwork_ids) & set(past.artwork_ids)))
    artwork_overlap = _overlap_ratio(candidate.artwork_ids, past.artwork_ids)

    shared_artists = tuple(sorted(set(candidate.artists) & set(past.artists)))
    artist_overlap = _overlap_ratio(candidate.artists, past.artists)

    has_story_pair = bool(story_a and story_b)
    has_topic_pair = bool(exact_topic_id or (topic_a and topic_b))
    has_title_pair = bool(title_a and title_b)

    # Combine available narrative signals dynamically to tolerate missing fields.
    weighted_terms: list[tuple[float, float]] = []
    if has_story_pair:
        weighted_terms.append((story_score, 0.62))
    if has_topic_pair:
        weighted_terms.append((topic_score, 0.23))
    if has_title_pair:
        weighted_terms.append((title_substance_score, 0.15))

    if weighted_terms:
        total_weight = sum(weight for _, weight in weighted_terms)
        narrative_core = sum(val * weight for val, weight in weighted_terms) / total_weight
    else:
        narrative_core = 0.0

    # If the story summary itself strongly repeats the same claim, do not let a
    # differently phrased title or broader topic dilute it below detection.
    if has_story_pair and story_score >= 0.50 and len(shared_story) >= MIN_SHARED_STORY_CONCEPTS:
        narrative_core = max(narrative_core, round(0.85 * story_score + 0.15 * max(topic_score, title_substance_score), 4))

    suppressed_reasons: list[str] = []
    superficial_title_style = (
        _has_superficial_title_style_similarity(candidate.title, past.title)
        and title_substance_score < 0.35
    )

    # Guard: if both drafts have substantive story summaries and those summaries
    # diverge sharply, do not allow title wording or format to trigger a match.
    if (
        has_story_pair
        and len(story_a) >= 3
        and len(story_b) >= 3
        and story_score < 0.22
        and not exact_topic_id
        and topic_score < 0.30
    ):
        narrative_core = min(narrative_core, 0.25)
        if superficial_title_style or title_substance_score >= 0.25:
            suppressed_reasons.append("title_style_similarity_without_story_overlap")
    elif superficial_title_style and narrative_core < warning_threshold:
        suppressed_reasons.append("title_style_similarity_without_story_overlap")

    combined = narrative_core
    # Format and motif overlap only reinforce an already meaningful narrative signal.
    if narrative_core >= 0.30:
        if same_format:
            combined += 0.07
        if shared_motifs:
            combined += min(0.08, 0.04 * len(shared_motifs))

    similarity_score = round(min(1.0, max(0.0, combined)), 4)

    all_shared_concepts = tuple(
        sorted(set(shared_story) | set(shared_topic) | set(shared_title))
    )
    has_substantive_claim_overlap = (
        len(all_shared_concepts) >= MIN_SHARED_STORY_CONCEPTS
        or exact_topic_id
        or (len(shared_story) >= MIN_SHARED_STORY_CONCEPTS)
    )
    warning = bool(
        similarity_score >= warning_threshold and has_substantive_claim_overlap
    )

    if not warning:
        warning_level = "none"
        match_type = "none"
        if shared_artworks:
            suppressed_reasons.append("shared_artwork_alone_not_a_warning")
        if shared_artists:
            suppressed_reasons.append("shared_artist_alone_not_a_warning")
    else:
        warning_level = "high" if similarity_score >= high_warning_threshold else "medium"
        if not shared_artworks and (story_score >= 0.40 or topic_score >= 0.50):
            match_type = "same_claim_different_artworks"
        elif shared_artworks:
            match_type = "similar_story_with_shared_artworks"
        else:
            match_type = "similar_story_and_topic"

    reasons: list[str] = []
    if story_score >= 0.35 and shared_story:
        preview = ", ".join(shared_story[:8])
        reasons.append(
            f"Overlapping story claim concepts ({len(shared_story)}): {preview}"
        )
    if shared_bigrams:
        bigram_preview = ", ".join(f"{a} {b}" for a, b in shared_bigrams[:4])
        reasons.append(f"Repeated claim phrasing: {bigram_preview}")
    if exact_topic_id:
        reasons.append(f"Same topic_id: {past.topic_id}")
    elif topic_score >= 0.35 and shared_topic:
        reasons.append(f"Overlapping topic concepts: {', '.join(shared_topic[:6])}")
    if title_substance_score >= 0.35 and shared_title:
        reasons.append(f"Substantive title overlap: {', '.join(shared_title[:5])}")
    if same_format and narrative_core >= 0.30:
        reasons.append(f"Same narrative format: {past.narrative_format}")
    if shared_motifs and narrative_core >= 0.30:
        reasons.append(f"Shared recurring motif(s): {', '.join(shared_motifs)}")
    if warning and not shared_artworks and candidate.artwork_ids and past.artwork_ids:
        reasons.append("Same core claim across completely different artworks")
    if warning and shared_artworks:
        reasons.append(
            f"Also shares {len(shared_artworks)} artwork(s): {', '.join(shared_artworks[:4])}"
        )

    signal_scores = {
        "story_summary": story_score,
        "topic": topic_score,
        "title_substance": title_substance_score,
        "narrative_format": format_score,
        "motif_overlap": motif_score,
        "artwork_overlap": artwork_overlap,
        "artist_overlap": artist_overlap,
    }

    return StorySimilarityMatch(
        draft_id=past.draft_id,
        title=past.title,
        similarity_score=similarity_score,
        warning=warning,
        warning_level=warning_level,
        match_type=match_type,
        signal_scores=signal_scores,
        reasons=tuple(reasons),
        shared_concepts=all_shared_concepts,
        shared_motifs=shared_motifs,
        shared_artwork_ids=shared_artworks,
        shared_artists=shared_artists,
        same_narrative_format=same_format,
        suppressed_reasons=tuple(dict.fromkeys(suppressed_reasons)),
    )


def detect_story_similarity(
    new_draft: Mapping[str, Any] | Any,
    past_drafts: Sequence[Mapping[str, Any] | Any],
    *,
    warning_threshold: float = DEFAULT_WARNING_THRESHOLD,
    high_warning_threshold: float = DEFAULT_HIGH_WARNING_THRESHOLD,
    top_k: int = DEFAULT_TOP_K,
    exclude_self: bool = True,
) -> StorySimilarityReport:
    """Detect whether a new draft is overly similar to recently prepared stories.

    Always advisory (`advisory_only=True`, `blocked=False`). Tolerates legacy or
    partially populated manifests and ignores invalid entries in `past_drafts`.
    """
    candidate = normalize_draft(new_draft, fallback_id="candidate")
    matches: list[StorySimilarityMatch] = []
    skipped = 0

    for idx, raw_past in enumerate(past_drafts or ()):
        if _coerce_mapping(raw_past) is None:
            skipped += 1
            continue
        past = normalize_draft(raw_past, fallback_id=f"past-{idx + 1}")
        if (
            exclude_self
            and candidate.draft_id != "candidate"
            and past.draft_id == candidate.draft_id
        ):
            skipped += 1
            continue
        match = compare_drafts(
            candidate,
            past,
            warning_threshold=warning_threshold,
            high_warning_threshold=high_warning_threshold,
        )
        matches.append(match)

    matches.sort(
        key=lambda m: (
            1 if m.warning else 0,
            m.similarity_score,
            len(m.shared_concepts),
        ),
        reverse=True,
    )

    warnings = tuple(m for m in matches if m.warning)
    limit = max(0, top_k)
    most_similar = tuple(matches[:limit]) if limit else ()

    return StorySimilarityReport(
        draft_id=candidate.draft_id,
        draft_title=candidate.title,
        advisory_only=True,
        blocked=False,
        has_warnings=bool(warnings),
        compared_count=len(matches),
        skipped_count=skipped,
        warnings=warnings,
        most_similar=most_similar,
        limitations=(
            "Local lexical, concept-normalized, and motif-based similarity over available "
            "draft fields. Advisory only; does not block publication and does not use "
            "external embeddings or deep paraphrasing models."
        ),
    )
