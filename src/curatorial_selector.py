"""Topic-first artwork selection engine with strict provenance, date, motif, and rights gates."""

from __future__ import annotations

import logging
import contextvars
from concurrent.futures import ThreadPoolExecutor
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from PIL import Image

from src.artwork_enrichment import load_enrichment, merge_into_record as merge_enrichment
from src.artwork_metadata import states_bce
from src.image_cache_policy import cache_size_bytes, cache_soft_limit_bytes, quarantine, write_sidecar
from src.production_metrics import count, stage
from src.editorial_memory import normalize_text
from src.models import NormalizedArtwork
from src.museum_attribution import names_a_forger
from src.museum_pool import (
    VERIFIED_RIGHTS_STATUSES,
    _download_verified_image,
    download_verified_image_with_reason,
    normalize_artist_name,
)

_DEFAULT_DOWNLOAD_VERIFIED_IMAGE = _download_verified_image

logger = logging.getLogger(__name__)

MIN_HIGH_RES_SHORT_EDGE = 600
DEFAULT_FALLBACK_COUNT = 3

_APPROXIMATE_DATE_RE = re.compile(
    r"(?:\bca\.?\b|\bc\.?\s*\d|\bcirca\b|\babout\b|\bapprox\.?\b|\bprobably\b|"
    r"\bbefore\b|\bafter\b|\bearly\b|\bmid\b|\blate\b|\bcentury\b|\bcenturies\b|\?)",
    re.IGNORECASE,
)
_YEAR_RANGE_RE = re.compile(r"\b\d{4}\s*[-–—/]\s*\d{2,4}\b|\b\d{4}s\b")
_FOUR_DIGIT_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")

_FOLLOWER_PREFIX_RE = re.compile(
    r"^(?:after|follower of|school of|workshop of|circle of|manner of|style of|attributed to|studio of|imitator of|"
    r"possibly|probably|perhaps|formerly|copy after|cast (?:possibly )?(?:after|by)|in the (?:style|manner) of|"
    r"assistant of|workshop or)\b",
    re.IGNORECASE,
)

_RESTRICTED_RIGHTS_RE = re.compile(
    r"(?:in\s+copyright|all\s+rights\s+reserved|copyright\s+protected|permission\s+required|©|\brestricted\b)",
    re.IGNORECASE,
)

_PUBLIC_DOMAIN_LICENSE_RE = re.compile(
    r"(?:cc0|public\s*domain|open\s*access|pdm|no\s+known\s+copyright)",
    re.IGNORECASE,
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\r?\n+")

_HONORIFIC_PREFIXES: frozenset[str] = frozenset(
    {
        "mr",
        "mrs",
        "ms",
        "miss",
        "madame",
        "mme",
        "monsieur",
        "lady",
        "lord",
        "sir",
        "dr",
        "prof",
        "professor",
        "baron",
        "baroness",
        "count",
        "countess",
        "duke",
        "duchess",
        "prince",
        "princess",
        "king",
        "queen",
        "general",
        "captain",
        "admiral",
        "colonel",
    }
)

_NON_GIVEN_NAME_PREFIXES: frozenset[str] = frozenset(
    {
        "the", "a", "an", "in", "on", "of", "at", "by", "for", "from", "with",
        "near", "under", "over", "during", "after", "before", "into", "through",
        "across", "amid", "between", "around", "about", "and", "or", "as", "to",
        "cold", "deep", "early", "late", "mid", "first", "last", "silent", "pale",
        "quiet", "still", "bleak", "harsh", "mild", "heavy", "light", "fresh",
        "falling", "white", "blue", "red", "black", "green", "gold", "golden",
        "silver", "dark", "bright", "clear", "dutch", "french", "english",
        "japanese", "chinese", "german", "italian", "spanish", "russian", "danish",
        "american", "turkish", "persian", "ottoman", "ming", "qing", "delft",
        "greek", "roman", "terracotta", "alabaster", "marble", "wooden", "stone",
        "iron", "copper", "bronze", "silk", "velvet", "old", "new", "great",
        "little", "small", "large", "high", "low", "north", "south", "east",
        "west", "mount", "mt", "saint", "st", "our", "holy", "frozen", "snowy",
        "icy", "winter", "summer", "spring", "autumn", "fall", "life", "portrait",
        "view", "study", "sketch", "scene", "interior", "exterior", "landscape",
        "seascape", "cityscape", "moonlit", "candlelit", "sunlit", "rainy",
        "imitation", "painted", "glazed",
    }
)

_SCENE_OR_OBJECT_FOLLOWERS: frozenset[str] = frozenset(
    {
        "landscape", "landscapes", "scene", "scenes", "morning", "evening",
        "afternoon", "night", "day", "sky", "skies", "sun", "light", "air",
        "wind", "storm", "frost", "ice", "snow", "canal", "canals", "river",
        "road", "street", "village", "town", "forest", "woods", "trees", "garden",
        "park", "field", "meadow", "mountain", "hills", "valley", "view", "views",
        "horizon", "season", "stillness", "silence", "pastime", "pleasures",
        "skating", "sport", "sports", "festival", "solstice", "bowl", "vase",
        "dish", "cup", "jar", "plate", "tile", "tiles", "pot", "teapot", "vessel",
        "factory", "ware", "glaze", "enamel", "enamels", "gilding", "caddy",
    }
)

_PERSON_CONTEXT_RE = re.compile(
    r"\b(?:portrait\s+of|bust\s+of|head\s+of|likeness\s+of|wife\s+of|husband\s+of|"
    r"daughter\s+of|son\s+of|widow\s+of|mother\s+of|father\s+of|family\s+of)\b|"
    r"\(\s*\d{4}\s*[-–—]\s*\d{4}\s*\)",
    re.IGNORECASE,
)

_SURNAME_FOLLOW_RE = re.compile(
    r"^\s*(?:,\s*(?:wife|husband|daughter|son|widow|mother|father|born|died|nee|née)\b|\(\s*\d{4})",
    re.IGNORECASE,
)

_COMPANION_REFERENCE_RE = re.compile(
    r"\b(?:elsewhere\s+in\s+this\s+gallery|also\s+on\s+view(?:\s+in\s+this\s+gallery)?|"
    r"accompanies\s+a\s+(?:painting|work|piece)\s+of|pendant\s+to|"
    r"companion\s+(?:piece|painting|work)\s+to|"
    r"like\s+(?:winter|summer|spring|autumn)\s+and\s+(?:winter|summer|spring|autumn))\b",
    re.IGNORECASE,
)

_BIOGRAPHICAL_MENTION_RE = re.compile(
    r"\b(?:spent\s+(?:his|her|their)\s+career|training\s+was\s+limited\s+to|"
    r"trained\s+(?:as|in)|worked\s+(?:at|for)\s+the\b[^.]{0,60}\bfactory|"
    r"for\s+the\s+famous\b[^.]{0,40}\bfactory|painted\s+porcelain\s+for|"
    r"decorating\s+porcelain|studied\s+under|apprentice(?:d|ship)?\s+(?:as|in|to))\b",
    re.IGNORECASE,
)

_OTHER_SEASON_TITLE_RE = re.compile(r"\b(?:autumn|summer|spring)\b", re.IGNORECASE)
_WINTER_KEYWORDS: frozenset[str] = frozenset({"winter", "snow", "snowy", "ice", "icy", "frost", "frozen"})

_OBJECT_MATERIAL_FAMILIES: dict[str, dict[str, tuple[str, ...]]] = {
    "porcelain": {
        "triggers": ("porcelain", "delftware", "kraak"),
        "core": ("porcelain", "delftware", "delft blue", "kraak", "celadon", "blue and white"),
        "broad_material": ("ceramic", "ceramics", "stonepaste", "faience", "majolica", "stoneware", "earthenware", "pottery"),
    },
    "ceramic": {
        "triggers": ("ceramic", "ceramics", "pottery", "stoneware", "earthenware", "terracotta"),
        "core": ("ceramic", "ceramics", "porcelain", "stoneware", "earthenware", "stonepaste", "terracotta", "pottery", "delftware", "faience", "majolica", "celadon"),
        "broad_material": (),
    },
    "carpet_textile": {
        "triggers": ("carpet", "rug", "tapestry", "textile", "kilim"),
        "core": ("carpet", "rug", "tapestry", "textile", "kilim", "brocade", "embroidery"),
        "broad_material": ("woven", "wool", "silk"),
    },
    "metalwork": {
        "triggers": ("bronze", "silverware", "metalwork", "cloisonne", "enamel"),
        "core": ("bronze", "silverware", "metalwork", "cloisonne", "enamel", "brass", "pewter"),
        "broad_material": ("metal", "gilt"),
    },
    "stone_jade_ivory": {
        "triggers": ("jade", "ivory", "lacquer", "glassware"),
        "core": ("jade", "ivory", "lacquer", "glassware"),
        "broad_material": (),
    },
}

_TEXTILE_OBJECT_TYPES: tuple[str, ...] = ("carpet", "rug", "tapestry", "kilim", "embroidery")

_WEAK_OBJECT_CONTEXT_WORDS: frozenset[str] = frozenset(
    {
        "dutch", "chinese", "japanese", "french", "italian", "english", "german",
        "spanish", "persian", "ottoman", "turkish", "european", "american", "indian",
        "bowl", "vase", "cup", "dish", "plate", "jar", "pot", "table", "interior",
        "still life", "portrait", "blue", "white", "red", "gold",
    }
)

_PAINTING_CLASS_RE = re.compile(r"\b(?:painting|paintings|drawing|drawings|print|prints|watercolor|pastel)\b", re.IGNORECASE)
_PAINTING_MEDIUM_RE = re.compile(
    r"\b(?:oil\s+on|olieverf|tempera|acrylic|gouache|watercolor|watercolour|pastel|"
    r"ink\s+on\s+paper|ink\s+and\s+color|miniatuur\s+op\s+ivoor|canvas|panel|oak|karton)\b",
    re.IGNORECASE,
)
_COMPARATIVE_PAINTING_CUE_RE = re.compile(
    r"\b(?:still\s+lif(?:e|es)|painting|paintings|painted|tables|interiors|inside\s+\w+\s+paintings)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TopicEvidence:
    qualified: bool
    matched_keywords: tuple[str, ...] = ()
    supporting_keywords: tuple[str, ...] = ()
    evidence_sources: tuple[str, ...] = ()
    match_kind: str = "motif"
    rejection_reason: str | None = None
    justification_en: str = ""
    justification_tr: str = ""
    # Curatorial tier: "primary" (the work depicts the topic's subject), "secondary"
    # (an explainable but looser link), or "rejected".
    tier: str = "primary"
    strength: float = 1.0
    relevance: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier if self.qualified else "rejected",
            "strength": round(self.strength, 3),
            "relevance": dict(self.relevance) if self.relevance else None,
            "qualified": self.qualified,
            "matched_keywords": list(self.matched_keywords),
            "supporting_keywords": list(self.supporting_keywords),
            "evidence_sources": list(self.evidence_sources),
            "match_kind": self.match_kind,
            "rejection_reason": self.rejection_reason,
            "justification_en": self.justification_en,
            "justification_tr": self.justification_tr,
        }


@dataclass(frozen=True)
class SelectionResult:
    topic_id: str
    sufficient: bool
    selected: tuple[dict[str, Any], ...]
    rejected_counts: dict[str, int] = field(default_factory=dict)
    min_works: int = 4
    target_works: int = 6
    notes: tuple[str, ...] = ()
    fallbacks: tuple[dict[str, Any], ...] = ()
    replacements: tuple[dict[str, Any], ...] = ()
    failed_candidates: tuple[dict[str, Any], ...] = ()
    fallbacks_exhausted: bool = False
    # Curatorial audit: the topic profile, the primary/secondary make-up of the
    # selection, rejected candidates with reasons, and (when the topic cannot be
    # filled honestly) a structured shortfall report instead of filler works.
    profile: dict[str, Any] | None = None
    composition: dict[str, Any] | None = None
    rejected_candidates: tuple[dict[str, Any], ...] = ()
    shortfall: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": dict(self.profile) if self.profile else None,
            "composition": dict(self.composition) if self.composition else None,
            "rejected_candidates": [dict(item) for item in self.rejected_candidates],
            "shortfall": dict(self.shortfall) if self.shortfall else None,
            "topic_id": self.topic_id,
            "sufficient": self.sufficient,
            "selected": [dict(item) for item in self.selected],
            "rejected_counts": dict(self.rejected_counts),
            "min_works": self.min_works,
            "target_works": self.target_works,
            "notes": list(self.notes),
            "fallbacks": [dict(item) for item in self.fallbacks],
            "replacements": [dict(item) for item in self.replacements],
            "failed_candidates": [dict(item) for item in self.failed_candidates],
            "fallbacks_exhausted": self.fallbacks_exhausted,
        }


def _to_artwork_dict(item: Mapping[str, Any] | NormalizedArtwork) -> dict[str, Any]:
    if isinstance(item, NormalizedArtwork):
        data = item.model_dump()
        data["canonical_id"] = item.canonical_id
        return data
    data = dict(item)
    if not data.get("canonical_id"):
        src = str(data.get("source") or "museum").strip().lower()
        sid = str(data.get("source_id") or data.get("id") or "").strip()
        if sid:
            data["canonical_id"] = f"{src}_{sid}" if not sid.startswith(f"{src}_") else sid
    return data


def _artwork_id(item: Mapping[str, Any]) -> str:
    return str(
        item.get("canonical_id")
        or item.get("artwork_id")
        or item.get("id")
        or f"{item.get('source', 'museum')}_{item.get('source_id', '')}"
    ).strip()


def parse_exact_year(date_str: Any) -> int | None:
    """Parse an exact single year, strictly rejecting approximate dates and ranges."""
    if isinstance(date_str, int) and 1000 <= date_str <= 2029:
        return date_str
    text = str(date_str or "").strip()
    if not text:
        return None
    if _APPROXIMATE_DATE_RE.search(text) or _YEAR_RANGE_RE.search(text) or states_bce(text):
        return None
    years = _FOUR_DIGIT_YEAR_RE.findall(text)
    if len(years) != 1:
        return None
    return int(years[0])


def parse_year_span(date_str: Any) -> tuple[int, int] | None:
    """Parse a single year or year range (start, end) for bounded period checks. BCE dates have no CE span."""
    if isinstance(date_str, int) and 1000 <= date_str <= 2029:
        return (date_str, date_str)
    text = str(date_str or "").strip()
    if not text or states_bce(text):
        return None
    # Handle short ranges like "1885-89"
    short_range = re.search(r"\b(1[0-9]{3}|20[0-2][0-9])\s*[-–—/]\s*(\d{2})\b", text)
    if short_range:
        start = int(short_range.group(1))
        end = int(short_range.group(1)[:2] + short_range.group(2))
        if end < start:
            end += 100
        return (start, end)
    # Handle decades like "1880s"
    decade = re.search(r"\b(1[0-9]{2}0)s\b", text)
    if decade:
        start = int(decade.group(1))
        return (start, start + 9)
    years = [int(y) for y in _FOUR_DIGIT_YEAR_RE.findall(text)]
    if not years:
        return None
    return (min(years), max(years))


def is_public_domain_candidate(item: Mapping[str, Any]) -> bool:
    """Verify that the artwork is explicitly public domain / open access without restrictions."""
    if item.get("is_public_domain") is False:
        return False

    rights_status = str(item.get("rights_status") or "").strip().upper()
    if rights_status and rights_status not in VERIFIED_RIGHTS_STATUSES:
        return False

    for field_name in ("copyright_notice", "rights_text", "license"):
        text = str(item.get(field_name) or "").strip()
        if text and _RESTRICTED_RIGHTS_RE.search(text):
            return False

    if item.get("is_public_domain") is True:
        return True
    if rights_status in VERIFIED_RIGHTS_STATUSES:
        return True
    license_text = str(item.get("license") or "")
    rights_text = str(item.get("rights_text") or "")
    if _PUBLIC_DOMAIN_LICENSE_RE.search(f"{license_text} {rights_text}"):
        return True
    return False


_ARTIST_ID_RE = re.compile(r"^\s*\d+(?:\s*\|\s*\d+)*\s*$")


def has_unresolved_artist_id(item: Mapping[str, Any]) -> bool:
    """True when the maker field holds only numeric source ids instead of a name."""
    raw = item.get("artist_name") or item.get("artist")
    return bool(raw) and _ARTIST_ID_RE.match(str(raw)) is not None


def matches_artist_criteria(candidate_artist: Any, required_artist: str) -> bool:
    """Strict artist match supporting 'Last, First' and full-name checks while rejecting followers.

    Name forms come from the single alias table (src/artist_aliases.py): "Tiziano Vecellio"
    matches "Titian". A generation suffix the requirement lacks ("Hokusai II") is a different artist.
    """
    from src.artist_aliases import GENERATION_TOKENS, artist_name_forms

    raw = str(candidate_artist or "").strip()
    if not raw or _FOLLOWER_PREFIX_RE.search(raw) or names_a_forger(raw):
        return False
    cand_tokens = set(normalize_artist_name(raw).split())
    if (cand_tokens & GENERATION_TOKENS) - set(normalize_artist_name(required_artist).split()):
        return False
    return any(_matches_single_artist_name(raw, form) for form in artist_name_forms(required_artist))


def _matches_single_artist_name(raw: str, required_artist: str) -> bool:
    cand_norm = normalize_artist_name(raw)
    req_norm = normalize_artist_name(required_artist)
    if cand_norm in {"unknown", "unknown artist", "anonymous", "unidentified"}:
        return False
    if cand_norm == req_norm:
        return True

    req_tokens = [tok for tok in req_norm.split() if len(tok) >= 2]
    cand_tokens = set(cand_norm.split())
    if not req_tokens:
        return False

    # All required tokens appear in candidate name (handles "Monet, Claude" vs "Claude Monet" or middle names)
    if all(tok in cand_tokens for tok in req_tokens):
        return True

    # Single-token surname or mononym (e.g. "Rembrandt", "Hokusai") matched as whole token
    if len(req_tokens) == 1 and req_tokens[0] in cand_tokens:
        return True

    # Multi-token target: require surname match + first-name token or initial match
    surname = req_tokens[-1]
    given = req_tokens[0]
    if surname in cand_tokens and any(tok == given or (len(tok) == 1 and given.startswith(tok)) for tok in cand_tokens):
        return True

    return False


_CREDIT_DATE_FIELDS = (
    "year", "date", "creation_date", "date_text", "creation_date_display", "date_display", "year_created",
)


# Non-empty values that are not dates ("?-?" 121 and "n.d." 79 rows in the knowledge DB).
_PLACEHOLDER_DATES = frozenset({"?-?", "?", "n.d.", "n.d", "nd", "undated", "not dated", "unknown",
                                "unknown date", "date unknown"})


def _is_real_date(value: Any) -> bool:
    text = " ".join(str(value or "").split()).lower()
    return bool(text) and text not in _PLACEHOLDER_DATES and not text.startswith("http")


def has_credit_date(item: Mapping[str, Any]) -> bool:
    """True when a field the credit line takes its year from holds a real date (not "n.d.")."""
    return any(_is_real_date(item.get(key)) for key in _CREDIT_DATE_FIELDS)


def matches_exact_year(item: Mapping[str, Any], target_year: int) -> bool:
    """Check whether artwork has an exact verified single-year date matching target_year."""
    date_val = item.get("creation_date") or item.get("date") or item.get("year")
    exact = parse_exact_year(date_val)
    return exact is not None and exact == int(target_year)


def matches_year_range(item: Mapping[str, Any], year_range: Sequence[int]) -> bool:
    """Check whether artwork's date span falls strictly within [start_year, end_year]."""
    if len(year_range) != 2:
        return False
    start_bound, end_bound = int(year_range[0]), int(year_range[1])
    date_val = item.get("creation_date") or item.get("date") or item.get("year")
    span = parse_year_span(date_val)
    if span is None:
        return False
    return span[0] >= start_bound and span[1] <= end_bound


def _metadata_search_blob(item: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "title",
        "description",
        "style_or_period",
        "medium",
        "culture",
        "geographic_origin",
        "department",
        "classification",
        "artist_nationality",
    ):
        val = item.get(key)
        if val:
            parts.append(str(val))
    for list_key in ("tags", "subjects", "keywords"):
        val = item.get(list_key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, Sequence):
            parts.extend(str(x) for x in val if x)
    return normalize_text(" ".join(parts))


def _keyword_pattern(keyword: str) -> re.Pattern[str] | None:
    norm_kw = normalize_text(keyword)
    if not norm_kw:
        return None
    parts = [re.escape(part) for part in norm_kw.split()]
    if not parts:
        return None
    body = r"[\s\-]+".join(parts)
    return re.compile(rf"\b{body}(?:s|es|ed|ing)?\b", re.IGNORECASE)


def _strip_html(text: str) -> str:
    return _HTML_TAG_RE.sub(" ", text or "").strip()


def _is_person_name_hit(raw_text: str, start: int, end: int) -> bool:
    """Return True when a keyword hit in raw text is a person's surname/name rather than a motif."""
    matched_raw = raw_text[start:end].strip()
    if not matched_raw or " " in matched_raw:
        return False
    if not matched_raw[0].isupper():
        return False

    after = raw_text[end:]
    after_word_match = re.match(r"^\s+([A-Za-z]+)", after)
    if after_word_match and after_word_match.group(1).lower() in _SCENE_OR_OBJECT_FOLLOWERS:
        return False

    before = raw_text[:start]
    prev_word_match = re.search(r"([A-Za-z][A-Za-z.'-]*)\s+$", before)
    if not prev_word_match:
        return False
    prev_raw = prev_word_match.group(1)
    prev_clean = prev_raw.rstrip(".").lower()
    if prev_clean in _HONORIFIC_PREFIXES:
        return True
    if not prev_raw[0].isupper() or prev_clean in _NON_GIVEN_NAME_PREFIXES:
        return False

    # Look at the local sentence/clause surrounding the match.
    clause_start = max(before.rfind("."), before.rfind(";"), before.rfind("\n")) + 1
    clause_end_candidates = [pos for pos in (raw_text.find(".", end), raw_text.find(";", end), raw_text.find("\n", end)) if pos != -1]
    clause_end = min(clause_end_candidates) if clause_end_candidates else len(raw_text)
    clause = raw_text[clause_start:clause_end]
    if _PERSON_CONTEXT_RE.search(clause) or _SURNAME_FOLLOW_RE.search(after):
        return True
    return False


def _match_keyword_in_raw_text(
    raw_text: str,
    keyword: str,
    *,
    filter_person_names: bool = True,
    prose_mode: bool = False,
) -> tuple[bool, str | None]:
    """Check whether keyword appears as genuine evidence in raw_text, returning (matched, weak_reason)."""
    cleaned = _strip_html(raw_text)
    if not cleaned:
        return False, None
    pattern = _keyword_pattern(keyword)
    if pattern is None:
        return False, None

    weak_reason: str | None = None
    segments = _SENTENCE_SPLIT_RE.split(cleaned) if prose_mode else [cleaned]
    for segment in segments:
        seg = segment.strip()
        if not seg:
            continue
        matches = list(pattern.finditer(seg))
        if not matches:
            continue
        if prose_mode and _COMPANION_REFERENCE_RE.search(seg):
            weak_reason = weak_reason or "companion_reference_only"
            continue
        if prose_mode and _BIOGRAPHICAL_MENTION_RE.search(seg):
            weak_reason = weak_reason or "biographical_mention_only"
            continue
        for m in matches:
            if filter_person_names and _is_person_name_hit(seg, m.start(), m.end()):
                weak_reason = weak_reason or "weak_name_only_match"
                continue
            return True, None
    return False, weak_reason


# Field buckets that hold facts asserted only by a secondary source (Wikidata P180/P921/P135,
# or a whole record imported from Wikidata). They count as evidence, but no work becomes a
# primary candidate on them alone (see curatorial_relevance.assess_artwork_relevance).
DERIVED_FIELD_BASE: dict[str, str] = {
    "derived_subjects": "subjects",
    "derived_main_subject": "main_subject",
    "derived_context": "context",
    "derived_description": "description",
}


def _record_is_derived(item: Mapping[str, Any]) -> bool:
    """A record whose own metadata comes from Wikidata rather than the holding museum."""
    source = str(item.get("museum_code") or item.get("source") or "").strip().lower()
    return source == "wikidata" or _artwork_id(item).lower().startswith("wikidata_")


def _split_structured_and_prose_fields(item: Mapping[str, Any]) -> dict[str, list[str]]:
    """Separate raw metadata into field-typed text buckets for grounded topic evidence."""
    title = str(item.get("title") or "").strip()
    medium_parts = [str(item.get("medium") or "").strip()]
    class_parts = [
        str(item.get(k) or "").strip()
        for k in ("classification", "primary_type", "secondary_type", "department")
        if str(item.get(k) or "").strip()
    ]
    context_parts = [
        str(item.get(k) or "").strip()
        for k in ("style_or_period", "culture", "geographic_origin", "cultural_origin", "origin_place", "artist_nationality")
        if str(item.get(k) or "").strip()
    ]

    structured_subjects: list[str] = []
    prose_entries: list[str] = []
    seen_prose: set[str] = set()

    for list_key in ("tags", "subjects", "keywords"):
        val = item.get(list_key)
        entries: list[str] = []
        if isinstance(val, str) and val.strip():
            entries = [val.strip()]
        elif isinstance(val, Sequence):
            entries = [str(x).strip() for x in val if str(x).strip()]
        for entry in entries:
            stripped = _strip_html(entry)
            if not stripped:
                continue
            is_prose = len(stripped.split()) > 8 or ". " in stripped or "<p" in entry.lower()
            if is_prose:
                if stripped not in seen_prose:
                    seen_prose.add(stripped)
                    prose_entries.append(stripped)
            else:
                structured_subjects.append(stripped)

    # Unquotable museum prose (unverified text terms) still counts as selection evidence.
    for note in item.get("evidence_notes") or ():
        stripped = _strip_html(str(note))
        if stripped and stripped not in seen_prose:
            seen_prose.add(stripped)
            prose_entries.append(stripped)

    desc = _strip_html(str(item.get("description") or "").strip())
    if desc and desc not in seen_prose:
        # Avoid duplicating prose already extracted from subjects_json
        if not any(desc == p for p in prose_entries):
            prose_entries.append(desc)

    derived_tags = {str(t).strip().lower() for t in item.get("derived_subject_terms") or () if str(t).strip()}
    derived_main = {str(t).strip().lower() for t in item.get("derived_main_subject_terms") or () if str(t).strip()}
    main_subject = [str(t).strip() for t in item.get("main_subject_terms") or () if str(t).strip()]
    fields = {
        "title": [title] if title else [],
        "medium": [p for p in medium_parts if p],
        "classification": class_parts,
        "subjects": [t for t in structured_subjects if t.lower() not in derived_tags],
        # Whole-work subject statements (Wikidata P921, genre), unlike depicted-content tags.
        "main_subject": [t for t in main_subject if t.lower() not in derived_main],
        "context": context_parts,
        "description": prose_entries,
        "derived_subjects": [t for t in structured_subjects if t.lower() in derived_tags],
        "derived_main_subject": [t for t in main_subject if t.lower() in derived_main],
        "derived_context": [],
        "derived_description": [],
    }
    if _record_is_derived(item):
        # Tags, origin and the subject-joined description of a Wikidata-imported record are
        # all Wikidata statements; only its title names the work itself.
        for name, base in DERIVED_FIELD_BASE.items():
            fields[name] = fields[name] + fields[base]
            fields[base] = []
    return fields


def _detect_object_material_family(topic: Mapping[str, Any]) -> tuple[str | None, tuple[str, ...], tuple[str, ...]]:
    """Detect if topic centers on a physical object/material family and return (family, core_terms, broad_terms)."""
    title_norm = normalize_text(str(topic.get("title_en") or ""))
    criteria = topic.get("selection_criteria") or {}
    queries_norm = normalize_text(" ".join(str(q) for q in (criteria.get("search_queries") or ())))
    req_kw_norm = [normalize_text(str(k)) for k in (criteria.get("required_keywords") or ()) if normalize_text(str(k))]
    title_and_queries = f"{title_norm} {queries_norm}".strip()

    # Prefer specific porcelain family before generic ceramic family when porcelain/delftware is named.
    for family_name in ("porcelain", "ceramic", "carpet_textile", "metalwork", "stone_jade_ivory"):
        spec = _OBJECT_MATERIAL_FAMILIES[family_name]
        if any(
            re.search(rf"\b{re.escape(trig)}(?:s|es)?\b", title_and_queries)
            for trig in spec["triggers"]
        ):
            core_terms = list(spec["core"])
            broad_terms = list(spec["broad_material"])
            if family_name == "carpet_textile":
                # Carpets, tapestries and embroidery are different objects: a title that names
                # one ("Narrative Tapestries") is not answered by the others.
                named = [
                    t for t in _TEXTILE_OBJECT_TYPES
                    if re.search(rf"\b{re.escape(t)}(?:s|es|ies)?\b", title_norm)
                    or (t == "tapestry" and "tapestries" in title_norm)
                ]
                if named:
                    synonyms = {"carpet": ("carpet", "rug"), "rug": ("carpet", "rug")}
                    core_terms = list(dict.fromkeys(x for t in named for x in synonyms.get(t, (t,))))
                    broad_terms = []  # "wool" alone cannot tell a tapestry from a carpet
            for kw in req_kw_norm:
                if kw in core_terms or kw in broad_terms or kw in _WEAK_OBJECT_CONTEXT_WORDS:
                    continue
                # Preserve any explicit domain-specific object keyword not in weak context words
                if kw not in core_terms:
                    core_terms.append(kw)
            return family_name, tuple(dict.fromkeys(core_terms)), tuple(dict.fromkeys(broad_terms))
    return None, (), ()


def _topic_supports_comparative_paintings(topic: Mapping[str, Any]) -> bool:
    """Return True when an object/material topic explicitly aims to compare or include related paintings."""
    category = str(topic.get("category") or "").strip().lower()
    format_type = str(topic.get("format_type") or "").strip().upper()
    criteria = topic.get("selection_criteria") or {}
    text = " ".join(
        [
            str(topic.get("title_en") or ""),
            str(topic.get("description_en") or ""),
            " ".join(str(q) for q in (criteria.get("search_queries") or ())),
        ]
    )
    if category in {"comparative_art", "cross_cultural_dialogue"} or format_type == "D":
        return True
    return _COMPARATIVE_PAINTING_CUE_RE.search(text) is not None


def _evaluate_field_matches(
    fields: Mapping[str, list[str]],
    keywords: Sequence[str],
    *,
    filter_person_names: bool = True,
) -> tuple[dict[str, list[str]], list[str]]:
    """Match keywords across typed metadata fields and collect weak rejection reasons."""
    hits_by_field: dict[str, list[str]] = {
        "title": [],
        "medium": [],
        "classification": [],
        "subjects": [],
        "context": [],
        "description": [],
        "derived_subjects": [],
    }
    weak_reasons: list[str] = []

    for kw in keywords:
        kw_str = str(kw).strip()
        if not kw_str:
            continue
        for field_name in ("title", "medium", "classification", "subjects", "context", "description",
                           "derived_subjects"):
            prose_mode = field_name == "description"
            field_filter_names = filter_person_names and field_name in {
                "title", "subjects", "description", "derived_subjects"}
            for raw_val in fields.get(field_name, ()):
                ok, weak = _match_keyword_in_raw_text(
                    raw_val,
                    kw_str,
                    filter_person_names=field_filter_names,
                    prose_mode=prose_mode,
                )
                if ok:
                    if kw_str not in hits_by_field[field_name]:
                        hits_by_field[field_name].append(kw_str)
                    break
                if weak and weak not in weak_reasons:
                    weak_reasons.append(weak)
    return hits_by_field, weak_reasons


def evaluate_topic_evidence(
    item: Mapping[str, Any],
    topic: Mapping[str, Any],
) -> TopicEvidence:
    """Evaluate concrete topic evidence separately from weak keyword or name-only matches."""
    criteria = topic.get("selection_criteria") or {}
    req_keywords = [str(k).strip() for k in (criteria.get("required_keywords") or ()) if str(k).strip()]
    fields = _split_structured_and_prose_fields(item)
    obj_family, core_terms, broad_terms = _detect_object_material_family(topic)

    if obj_family is not None:
        all_core = list(core_terms)
        broad_set = set(broad_terms)
        supporting_pool = [
            kw for kw in req_keywords
            if normalize_text(kw) not in set(all_core) and normalize_text(kw) not in broad_set
        ]

        core_hits, weak_reasons = _evaluate_field_matches(fields, all_core, filter_person_names=True)
        broad_hits, _ = _evaluate_field_matches(fields, broad_terms, filter_person_names=True)
        support_hits, _ = _evaluate_field_matches(fields, supporting_pool, filter_person_names=True)

        medium_text = " ".join(fields["medium"])
        class_text = " ".join(fields["classification"])
        painting_like = bool(_PAINTING_CLASS_RE.search(class_text) or _PAINTING_MEDIUM_RE.search(medium_text))
        # A broad material is the support of a painting ("ink and color on silk", a hanging
        # scroll) rather than the object itself; only a core term makes it a textile/object.
        broad_counts = not painting_like
        # For a work classified or made like a painting, a core word later in the medium
        # names its mount ("...on silk mounted on paper and brocade") or a minor component
        # ("wood, beeswax, pigments, gold, textile"); only a leading core material ("porcelain
        # with enamels", misfiled as Painting) makes it the object itself.
        lead_segment = re.split(r",|;|\b(?:with|on|and|mounted)\b", medium_text.lower(), maxsplit=1)[0]
        core_medium = bool(core_hits["medium"]) and (
            broad_counts or any(term in lead_segment for term in core_hits["medium"])
        )
        has_object_material = bool(core_medium or (broad_counts and broad_hits["medium"]))
        has_object_class = bool(core_hits["classification"] or (broad_counts and broad_hits["classification"]))
        is_physical_object = has_object_material or has_object_class
        is_painting = (not is_physical_object) and painting_like

        # Concrete object/material path
        if is_physical_object:
            direct_core_material = core_medium
            direct_core_class_or_text = bool(
                core_hits["classification"]
                or core_hits["title"]
                or core_hits["subjects"]
                or core_hits["description"]
            )
            # Broad ceramic family accepts broad ceramic medium/class directly;
            # specific porcelain family requires concrete porcelain/delftware/blue-and-white evidence
            # in medium, classification, title, subjects, or depiction.
            broad_accepted = (
                obj_family != "porcelain"
                and broad_counts
                and (bool(broad_hits["medium"]) or bool(broad_hits["classification"]))
            )
            if direct_core_material or direct_core_class_or_text or broad_accepted:
                matched_core = list(
                    dict.fromkeys(
                        core_hits["medium"]
                        + core_hits["classification"]
                        + core_hits["title"]
                        + core_hits["subjects"]
                        + core_hits["description"]
                        + (broad_hits["medium"] + broad_hits["classification"] if broad_accepted else [])
                    )
                )
                sources = tuple(
                    f for f in ("medium", "classification", "title", "subjects", "description")
                    if core_hits[f] or (broad_accepted and broad_hits[f])
                )
                supporting = list(dict.fromkeys(kw for kws in support_hits.values() for kw in kws))
                core_label = ", ".join(matched_core[:3])
                return TopicEvidence(
                    qualified=True,
                    matched_keywords=tuple(matched_core),
                    supporting_keywords=tuple(supporting),
                    evidence_sources=sources,
                    match_kind="direct_object",
                    justification_en=f"Verified object material/classification evidence: {core_label}",
                    justification_tr=f"Dogrulanmis nesne malzeme/siniflandirma kaniti: {core_label}",
                )
            if core_hits["derived_subjects"]:
                # Only a secondary source (Wikidata) names the object: explainable, never primary.
                derived_label = ", ".join(core_hits["derived_subjects"][:3])
                return TopicEvidence(
                    qualified=True,
                    tier="secondary",
                    strength=0.6,
                    matched_keywords=tuple(core_hits["derived_subjects"]),
                    evidence_sources=("derived_subjects",),
                    match_kind="direct_object",
                    justification_en=f"Object named only by secondary-source tags: {derived_label}",
                    justification_tr=f"Nesne yalnizca ikincil kaynak etiketlerinde: {derived_label}",
                )

        # Comparative / cross-cultural painting path: require concrete core evidence in title or
        # structured subjects (the path is secondary-only, so secondary-source tags count here).
        depicted_core = list(dict.fromkeys(
            core_hits["title"] + core_hits["subjects"] + core_hits["derived_subjects"]))
        if is_painting:
            if not depicted_core:
                reason = (
                    "prose_background_only_for_painting"
                    if core_hits["description"]
                    else (weak_reasons[0] if weak_reasons else "weak_keyword_only_match")
                )
                return TopicEvidence(qualified=False, match_kind="rejected", rejection_reason=reason)
            if not _topic_supports_comparative_paintings(topic):
                return TopicEvidence(
                    qualified=False,
                    match_kind="rejected",
                    rejection_reason="object_topic_painting_not_supported",
                )
            sources = tuple(f for f in ("title", "subjects", "derived_subjects") if core_hits[f])
            supporting = list(dict.fromkeys(kw for kws in support_hits.values() for kw in kws))
            core_label = ", ".join(depicted_core[:3])
            src_label = "/".join(sources)
            return TopicEvidence(
                qualified=True,
                tier="secondary",
                strength=0.6,
                matched_keywords=tuple(depicted_core),
                supporting_keywords=tuple(supporting),
                evidence_sources=sources,
                match_kind="comparative_painting",
                justification_en=f"Comparative painting depicting {core_label} ({src_label}), supporting the cross-cultural topic",
                justification_tr=f"Karsilastirmali konu kapsaminda {core_label} betimleyen resim ({src_label})",
            )

        reason = weak_reasons[0] if weak_reasons else "weak_keyword_only_match"
        return TopicEvidence(qualified=False, match_kind="rejected", rejection_reason=reason)

    # Standard motif / period / geography / atmosphere / artist topics.
    # Every artwork needs explainable metadata evidence; a topic without
    # verifiable subject terms qualifies nothing (no "criteria only" pass-through).
    from src.curatorial_relevance import assess_artwork_relevance

    assessment = assess_artwork_relevance(item, topic)
    if not assessment.qualified:
        return TopicEvidence(
            qualified=False,
            match_kind="rejected",
            tier="rejected",
            strength=0.0,
            rejection_reason=assessment.rejection_reason or "motif_keyword_mismatch",
            relevance=assessment.to_dict(),
        )
    matched = list(dict.fromkeys([*assessment.anchor_hits, *assessment.related_hits]))
    field_order = ("title", "subjects", "artist", "medium", "classification", "context", "description",
                   "derived_subjects", "derived_main_subject", "derived_context",
                   "derived_description")
    used_fields = {f for fs in (*assessment.anchor_hits.values(), *assessment.related_hits.values()) for f in fs}
    sources = tuple(f for f in field_order if f in used_fields)
    if not matched and assessment.structural_hits:
        kind = "structural"
    elif assessment.tier == "primary":
        kind = "motif"
    else:
        kind = "related_motif"
    return TopicEvidence(
        qualified=True,
        matched_keywords=tuple(matched or assessment.generic_hits),
        evidence_sources=sources,
        match_kind=kind,
        justification_en=assessment.reason_en.rstrip("."),
        justification_tr=assessment.reason_tr.rstrip("."),
        tier=assessment.tier,
        strength=assessment.strength,
        relevance=assessment.to_dict(),
    )


def find_matched_keywords(item: Mapping[str, Any], required_keywords: Sequence[str]) -> list[str]:
    """Return required keywords backed by genuine metadata evidence (excluding surname/companion false positives)."""
    fields = _split_structured_and_prose_fields(item)
    hits_by_field, _ = _evaluate_field_matches(fields, required_keywords, filter_person_names=True)
    return list(
        dict.fromkeys(
            hits_by_field["title"]
            + hits_by_field["subjects"]
            + hits_by_field["medium"]
            + hits_by_field["classification"]
            + hits_by_field["context"]
            + hits_by_field["description"]
        )
    )


def _has_valid_image_spec(item: Mapping[str, Any]) -> bool:
    """Check image URL/local path presence and known resolution bounds."""
    local_path = item.get("local_path") or item.get("image_path")
    image_url = str(item.get("image_url") or "").strip()
    if not local_path and not image_url:
        return False

    w = item.get("image_width")
    h = item.get("image_height")
    if w is not None and h is not None:
        try:
            wi, hi = int(w), int(h)
        except (TypeError, ValueError):
            return False
        if min(wi, hi) < MIN_HIGH_RES_SHORT_EDGE:
            return False
        ratio = wi / max(1, hi)
        if ratio < 0.35 or ratio > 2.85:
            return False
    return True


def _normalize_failure_reason(raw_reason: str | None) -> tuple[str, str]:
    text = str(raw_reason or "").strip()
    if not text:
        return "download_failed", "Image download failed"
    lowered = text.lower()
    http_match = re.match(r"^http\s+(\d{3})\b", lowered)
    if http_match:
        code = http_match.group(1)
        return f"http_{code}", f"HTTP {code}"
    if "invalid_image" in lowered or "corrupt" in lowered or "resolution" in lowered or "aspect_ratio" in lowered:
        return "invalid_image", text
    if "missing_image" in lowered:
        return "missing_image", text
    if "request_error" in lowered or "timeout" in lowered:
        return "download_error", text
    return "download_failed", text


def _artwork_audit_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "canonical_id": _artwork_id(item),
        "title": str(item.get("title") or "").strip(),
        "artist": str(item.get("artist") or item.get("artist_name") or "").strip(),
        "year": str(item.get("year") or item.get("creation_date") or item.get("date") or "").strip(),
        "museum": str(item.get("museum") or item.get("museum_name") or item.get("source") or "").strip(),
        "source": str(item.get("source") or "").strip(),
        "source_url": str(item.get("source_url") or item.get("artwork_url") or "").strip(),
        "image_url": str(item.get("image_url") or "").strip(),
        "license": str(item.get("license") or item.get("image_license") or "").strip(),
        "rights_status": str(item.get("rights_status") or "").strip(),
        "library_origin": str(item.get("library_origin") or "").strip() or None,
    }


def _has_eligible_fallback_source(item: Mapping[str, Any]) -> bool:
    if not is_public_domain_candidate(item):
        return False
    if not _has_valid_image_spec(item):
        return False
    local_path = item.get("local_path") or item.get("image_path")
    image_url = str(item.get("image_url") or "").strip()
    return bool((local_path and Path(str(local_path)).is_file()) or image_url.startswith(("https://", "http://")))


def _validate_local_image_file(path: Path) -> tuple[bool, int, int, str | None]:
    if not path.is_file() or path.stat().st_size < 1024:
        return False, 0, 0, "invalid_image_too_small"
    try:
        with Image.open(path) as im:
            im.load()
            w, h = im.size
        if min(w, h) < MIN_HIGH_RES_SHORT_EDGE:
            return False, 0, 0, f"invalid_image_resolution_{w}x{h}"
        ratio = w / max(1, h)
        if ratio < 0.35 or ratio > 2.85:
            return False, 0, 0, f"invalid_image_aspect_ratio_{w}x{h}"
        return True, w, h, None
    except Exception:
        return False, 0, 0, "invalid_image"


def _find_cached_image_path(canonical_id: str, cache_dirs: Sequence[Path]) -> Path | None:
    if not canonical_id or not cache_dirs:
        return None
    safe_cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", canonical_id)
    for directory in cache_dirs:
        if not directory:
            continue
        base = Path(directory)
        for ext in (".jpg", ".jpeg", ".png"):
            candidate = base / f"{safe_cid}{ext}"
            if candidate.is_file():
                return candidate
    return None


def _ensure_cached_image_with_reason_impl(
    item: dict[str, Any],
    *,
    cache_dir: Path | None,
    allow_download: bool,
    cache_dirs: Sequence[Path] = (),
    require_valid_local: bool = False,
) -> tuple[bool, str | None]:
    """Reuse cached local image when valid; optionally download via official museum URL and report failure reason."""
    if cache_dir is None and not cache_dirs and not require_valid_local:
        return True, None

    invalid_local_reason: str | None = None
    existing = item.get("local_path") or item.get("image_path")
    if existing and Path(str(existing)).is_file():
        existing_path = Path(str(existing))
        if not allow_download and not require_valid_local:
            item["local_path"] = str(existing_path)
            return True, None
        valid, w, h, reason = _validate_local_image_file(existing_path)
        if valid:
            item["local_path"] = str(existing_path)
            item["image_path"] = str(existing_path)
            item["image_width"] = w
            item["image_height"] = h
            item["image_cache_hit"] = True
            return True, None
        invalid_local_reason = reason or "invalid_image"
        image_url = str(item.get("image_url") or "").strip()
        if not allow_download and not cache_dirs and cache_dir is None:
            return False, invalid_local_reason
        if allow_download and not image_url and not cache_dirs and cache_dir is None:
            return False, invalid_local_reason

    cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", _artwork_id(item))
    candidate_paths: list[tuple[Path, bool]] = []
    seen_paths: set[Path] = set()
    if existing:
        try:
            seen_paths.add(Path(str(existing)).resolve())
        except OSError:
            pass
    for extra_dir in cache_dirs:
        if not extra_dir:
            continue
        found = _find_cached_image_path(cid, (Path(extra_dir),))
        if found is not None:
            resolved = found.resolve()
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                candidate_paths.append((found, False))
    dest = (Path(cache_dir) / f"{cid}.jpg") if cache_dir is not None else None
    if dest is not None and dest.is_file() and dest.stat().st_size > 0:
        resolved_dest = dest.resolve()
        if resolved_dest not in seen_paths:
            seen_paths.add(resolved_dest)
            candidate_paths.append((dest, True))

    for local_candidate, unlink_if_invalid in candidate_paths:
        if not allow_download and not require_valid_local:
            item["local_path"] = str(local_candidate)
            return True, None
        valid, w, h, reason = _validate_local_image_file(local_candidate)
        if valid:
            item["local_path"] = str(local_candidate)
            item["image_path"] = str(local_candidate)
            item["image_width"] = w
            item["image_height"] = h
            item["image_cache_hit"] = True
            return True, None
        invalid_local_reason = reason or "invalid_image"
        if unlink_if_invalid and allow_download:
            quarantine(local_candidate, invalid_local_reason)

    image_url = str(item.get("image_url") or "").strip()
    if not allow_download:
        if require_valid_local:
            return False, invalid_local_reason or "missing_cached_image"
        return True, None
    if not image_url:
        return False, invalid_local_reason or "missing_image_url"
    if dest is None:
        return False, invalid_local_reason or "missing_cache_dir"

    dest.parent.mkdir(parents=True, exist_ok=True)
    if _download_verified_image is _DEFAULT_DOWNLOAD_VERIFIED_IMAGE:
        ok, w, h, reason = download_verified_image_with_reason(image_url, dest)
    else:
        raw_result = _download_verified_image(image_url, dest)
        if isinstance(raw_result, tuple) and len(raw_result) == 4:
            ok, w, h, reason = raw_result
        else:
            ok, w, h = raw_result
            reason = None if ok else "download_failed"
    if not ok:
        return False, reason or "download_failed"
    if dest.is_file():
        valid, vw, vh, invalid_reason = _validate_local_image_file(dest)
        if not valid:
            quarantine(dest, invalid_reason or "invalid_image")
            return False, invalid_reason or "invalid_image"
        w = w or vw
        h = h or vh
        write_sidecar(dest, item, width=w, height=h)
    item["local_path"] = str(dest)
    item["image_path"] = str(dest)
    item["image_width"] = w
    item["image_height"] = h
    item["image_cache_hit"] = False
    return True, None


PREFETCH_WORKERS = 4


def _prefetch_images(
    items: Sequence[dict[str, Any]],
    *,
    cache_dir: Path | None,
    cache_dirs: Sequence[Path],
) -> None:
    """Download the planned primary images concurrently before the ordered pass.

    Only works that will be used anyway are fetched (no speculative fallbacks). The
    per-host gate in museum_pool keeps it to two requests per museum at a time, so the
    gain comes from overlapping different museums and slow responses. The ordered loop
    afterwards finds the files in the cache; failures are retried there only through the
    failure memory (no second request for a URL that just failed).
    """
    if cache_dir is None or len(items) < 2:
        return
    if cache_size_bytes(cache_dir) > cache_soft_limit_bytes():
        count("image_prefetch_skipped_cache_over_soft_limit")
        return
    pending = []
    for item in items:
        cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", _artwork_id(item))
        existing = item.get("local_path") or item.get("image_path")
        if existing and Path(str(existing)).is_file():
            continue
        if _find_cached_image_path(cid, (Path(cache_dir), *map(Path, cache_dirs))) is not None:
            continue
        if str(item.get("image_url") or "").startswith(("https://", "http://")):
            pending.append(item)
    if len(pending) < 2:
        return
    count("image_prefetch_batches")
    count("image_prefetch_items", len(pending))

    def _job(item: dict[str, Any]) -> None:
        try:
            _ensure_cached_image_with_reason_impl(
                dict(item), cache_dir=cache_dir, allow_download=True, cache_dirs=cache_dirs
            )
        except Exception:  # noqa: BLE001 - the ordered pass reports the real failure
            pass

    with ThreadPoolExecutor(max_workers=min(PREFETCH_WORKERS, len(pending))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, _job, item) for item in pending]
        for fut in futures:
            fut.result()



def _ensure_cached_image_with_reason(*args: Any, **kwargs: Any):
    """Timed wrapper (stage "image_prep") around the cached-image check and download."""
    with stage("image_prep"):
        ok, reason = _ensure_cached_image_with_reason_impl(*args, **kwargs)
    item = args[0] if args else kwargs.get("item")
    if isinstance(item, dict) and kwargs.get("allow_download"):
        hit = item.get("image_cache_hit")
        if not ok:
            count("image_prep_failures")
        elif hit is True:
            count("image_cache_hits")
        elif hit is False:
            count("image_cache_misses")
    return ok, reason

def _ensure_cached_image(
    item: dict[str, Any],
    *,
    cache_dir: Path | None,
    allow_download: bool,
) -> bool:
    """Reuse cached local image when present; optionally download via museum_pool helper."""
    ok, _ = _ensure_cached_image_with_reason(
        item,
        cache_dir=cache_dir,
        allow_download=allow_download,
    )
    return ok


def build_inclusion_reasons(
    item: Mapping[str, Any],
    topic: Mapping[str, Any],
    matched_keywords: Sequence[str],
    *,
    evidence: TopicEvidence | None = None,
) -> tuple[str, str]:
    """Generate grounded, non-speculative EN and TR inclusion reasons from verified metadata only."""
    criteria = topic.get("selection_criteria") or {}
    artist = str(item.get("artist_name") or item.get("artist") or "Unknown Artist").strip()
    date_display = str(item.get("creation_date") or item.get("date") or "").strip()
    museum = str(item.get("museum_name") or item.get("source") or "museum collection").strip()
    medium = str(item.get("medium") or "").strip()

    en_parts: list[str] = []
    tr_parts: list[str] = []

    if criteria.get("artist"):
        en_parts.append(f"Verified work by {artist}")
        tr_parts.append(f"{artist} imzalı doğrulanmış eser")
    if criteria.get("exact_year"):
        yr = criteria["exact_year"]
        en_parts.append(f"Dated precisely to {yr}")
        tr_parts.append(f"Kesin olarak {yr} yılına tarihleniyor")
    elif criteria.get("year_range"):
        start_y, end_y = criteria["year_range"]
        if date_display:
            en_parts.append(f"Dated {date_display}, within the {start_y}-{end_y} span")
            tr_parts.append(f"{date_display} tarihli, {start_y}-{end_y} aralığında yer alıyor")
        else:
            en_parts.append(f"Falls within the {start_y}-{end_y} period")
            tr_parts.append(f"{start_y}-{end_y} dönem aralığına giriyor")
    elif date_display:
        en_parts.append(f"Dated {date_display}")
        tr_parts.append(f"{date_display} tarihli")

    if evidence is not None and evidence.justification_en:
        en_parts.append(evidence.justification_en)
        tr_parts.append(evidence.justification_tr or evidence.justification_en)
    elif matched_keywords:
        kw_str = ", ".join(matched_keywords[:3])
        en_parts.append(f"Metadata documents the motif: {kw_str}")
        tr_parts.append(f"Eser kaydında geçen motifler: {kw_str}")

    if medium:
        en_parts.append(f"Medium: {medium}")
        tr_parts.append(f"Teknik: {medium}")

    en_parts.append(f"Public-domain record from {museum}")
    tr_parts.append(f"{museum} koleksiyonundan kamu malı kayıt")

    reason_en = ". ".join(en_parts).replace("\u2014", " - ") + "."
    reason_tr = ". ".join(tr_parts) + "."
    return reason_en, reason_tr


def _inventory_candidates(
    path: Path, tokens: list[str], artist: str, limit: int
) -> list[dict[str, Any]]:
    import csv
    import io
    import json
    from contextlib import ExitStack
    from urllib.parse import quote
    from zipfile import ZipFile

    ranked: list[tuple[int, str, dict[str, Any]]] = []
    with ExitStack() as stack:
        if path.suffix.lower() == ".zip":
            archive = stack.enter_context(ZipFile(path))
            binary = stack.enter_context(archive.open("COLLECTION-INVENTORY.csv"))
            stream = stack.enter_context(io.TextIOWrapper(binary, encoding="utf-8-sig", newline=""))
        else:
            stream = stack.enter_context(path.open(encoding="utf-8-sig", newline=""))
        for row in csv.DictReader(stream):
            if row.get("rights_state") != "verified_open_usable" or row.get("work_copyright_status") != "public_domain":
                continue
            if row.get("image_license") not in {"CC0-1.0", "PDM-1.0", "OPEN_ACCESS"}:
                continue
            artist_name = row.get("artist_name", "")
            if artist and not matches_artist_criteria(artist_name, artist):
                continue
            title_artist = normalize_text(f"{row['title']} {artist_name}")
            classification = normalize_text(" ".join(row.get(key, "") for key in (
                "primary_type", "secondary_type", "artistic_technique_json", "cultural_origin", "collection",
            )))
            score = sum(3 if token in title_artist else int(token in classification) for token in tokens)
            if not score:
                continue

            museum = row["museum_code"]
            object_id = quote(row["source_object_id"], safe="")
            source_urls = {
                "aic": f"https://www.artic.edu/artworks/{object_id}",
                "cma": f"https://www.clevelandart.org/art/{quote(row['accession_number'] or object_id, safe='')}",
                "nga": f"https://www.nga.gov/collection/art-object-page.{object_id}.html",
            }
            source_url = source_urls.get(museum)
            if not source_url or not row.get("image_url"):
                continue
            row.update(
                source={"cma": "cleveland"}.get(museum, museum),
                source_id=row["source_object_id"],
                source_url=source_url,
                year=row["creation_date"],
                medium=", ".join(json.loads(row["artistic_technique_json"])),
                license=row["image_license"],
                is_public_domain=True,
                rights_status="CONFIRMED_PUBLIC_DOMAIN",
                library_origin="inventory_csv",
            )
            ranked.append((-score, row["canonical_id"], row))

    ranked.sort(key=lambda item: item[:2])
    return [row for _, _, row in ranked[:limit]]


def _normalize_sqlite_artwork_row(
    row: Mapping[str, Any],
    *,
    cache_dirs: Sequence[Path] = (),
) -> dict[str, Any]:
    import json

    rec = _to_artwork_dict(dict(row))
    raw_tech = rec.get("artistic_technique_json")
    medium = ""
    if raw_tech:
        try:
            parsed_tech = json.loads(str(raw_tech))
            if isinstance(parsed_tech, list):
                medium = ", ".join(str(x).strip() for x in parsed_tech if str(x).strip())
        except Exception:
            medium = str(raw_tech).strip()
    raw_subjects = rec.get("subjects_json")
    subjects: list[str] = []
    if raw_subjects:
        try:
            parsed_subjects = json.loads(str(raw_subjects))
            if isinstance(parsed_subjects, list):
                subjects = [str(x).strip() for x in parsed_subjects if str(x).strip()]
        except Exception:
            subjects = [str(raw_subjects).strip()] if str(raw_subjects).strip() else []

    cid = _artwork_id(rec)
    rec.update(
        id=cid,
        canonical_id=cid,
        source=rec.get("museum_code") or rec.get("source") or "",
        source_id=rec.get("source_object_id") or rec.get("source_id") or "",
        artist=rec.get("artist_name") or rec.get("artist") or "",
        artist_name=rec.get("artist_name") or rec.get("artist") or "",
        museum=rec.get("museum_name") or rec.get("museum") or rec.get("museum_code") or "",
        museum_name=rec.get("museum_name") or rec.get("museum") or rec.get("museum_code") or "",
        source_url=rec.get("museum_record_url") or rec.get("source_url") or "",
        artwork_url=rec.get("museum_record_url") or rec.get("artwork_url") or "",
        year=rec.get("creation_date") or rec.get("year") or "",
        date=rec.get("creation_date") or rec.get("date") or "",
        medium=medium or str(rec.get("medium") or ""),
        subjects=subjects,
        description=" ".join(subjects) if subjects else str(rec.get("description") or ""),
        license=rec.get("image_license") or rec.get("license") or "",
        is_public_domain=True,
        rights_status="CONFIRMED_PUBLIC_DOMAIN",
        quality_score=float(rec.get("curator_score") or rec.get("quality_score") or 70.0),
        library_origin="sqlite",
    )
    # Cultural context for cross-cultural balance (never shown to viewers as-is).
    for key in ("region", "culture", "cultural_origin"):
        if rec.get(key) and not str(rec.get(key)).strip().lower() == "unknown":
            rec.setdefault(f"context_{key}", str(rec[key]).strip())
    if cache_dirs and not rec.get("local_path") and not rec.get("image_path"):
        cached_path = _find_cached_image_path(cid, cache_dirs)
        if cached_path is not None:
            rec["local_path"] = str(cached_path)
            rec["image_path"] = str(cached_path)
    return rec


def _load_trusted_enrichment(conn: Any, canonical_ids: Sequence[str]) -> dict[str, Any]:
    """Official-museum and ID-matched enrichment facts; never fatal for loading."""
    try:
        return load_enrichment(conn, [c for c in canonical_ids if c])
    except Exception as exc:  # noqa: BLE001 - enrichment is optional context
        logger.warning("Artwork enrichment unavailable: %s", exc)
        return {}


def load_archive_publish_ready_artworks(
    library_db: Path,
    *,
    cache_dirs: Sequence[Path] = (),
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Load rights-verified publish_ready artworks from the local SQLite archive."""
    import sqlite3

    db_path = Path(library_db)
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "normalized_artworks" not in tables:
            return []
        cols = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
        tier_guard = "AND archive_tier = 'publish_ready' " if "archive_tier" in cols else ""
        order_expr = (
            "COALESCE(curator_score, 0) DESC, canonical_id ASC"
            if "curator_score" in cols
            else "canonical_id ASC"
        )
        sql = (
            "SELECT * FROM normalized_artworks "
            "WHERE rights_state = 'verified_open_usable' "
            "AND work_copyright_status = 'public_domain' "
            "AND image_license IN ('CC0-1.0', 'PDM-1.0', 'OPEN_ACCESS') "
            f"{tier_guard}"
            f"ORDER BY {order_expr}"
        )
        params: list[Any] = []
        if limit is not None and limit > 0:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
        enrichment = _load_trusted_enrichment(conn, [str(row["canonical_id"]) for row in rows])
    finally:
        conn.close()

    # Build fast lookup map for cache directories to avoid repeated per-row stat calls.
    cache_index: dict[str, Path] = {}
    for directory in cache_dirs:
        if not directory:
            continue
        base = Path(directory)
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.is_file() and entry.suffix.lower() in {".jpg", ".jpeg", ".png"}:
                cache_index.setdefault(entry.stem, entry)

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in rows:
        rec = _normalize_sqlite_artwork_row(dict(row))
        merge_enrichment(rec, enrichment.get(str(row["canonical_id"])))
        cid = _artwork_id(rec)
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        safe_cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", cid)
        cached = cache_index.get(safe_cid)
        if cached is not None:
            rec["local_path"] = str(cached)
            rec["image_path"] = str(cached)
        results.append(rec)
    return results


def load_library_candidates_for_topic(
    topic: Mapping[str, Any],
    *,
    library_db: Path | None = None,
    library_inventory: Path | None = None,
    pool_index_path: Path | None = None,
    limit: int = 80,
    publish_ready_only: bool = False,
    include_pool_index: bool = True,
    cache_dirs: Sequence[Path] = (),
) -> list[dict[str, Any]]:
    """Query an explicit inventory export, or the existing SQLite and local pools."""
    import json
    import os
    import sqlite3

    criteria = topic.get("selection_criteria") or {}
    queries = [str(q).strip() for q in (criteria.get("search_queries") or ()) if str(q).strip()]
    if criteria.get("artist"):
        queries.insert(0, str(criteria["artist"]).strip())
    if not queries:
        queries = [str(topic.get("title_en") or "").strip()]
    obj_family, core_terms, broad_terms = _detect_object_material_family(topic)
    if obj_family is not None and not criteria.get("artist"):
        core_tokens = [
            tok.lower()
            for term in (*core_terms, *broad_terms[:2])
            for tok in re.findall(r"[a-zA-Z0-9]{3,}", term)
            if tok.lower() not in {"and", "the", "blue", "white"}
        ]
        tokens = list(dict.fromkeys(core_tokens))[:8]
    else:
        tokens = [tok.lower() for q in queries[:4] for tok in re.findall(r"[a-zA-Z0-9]{3,}", q)]
        tokens = list(dict.fromkeys(tokens))[:8]
    if library_inventory is not None:
        return _inventory_candidates(library_inventory, tokens, str(criteria.get("artist") or ""), limit)

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1) Optional 10,000-artwork SQLite library (Knowledge Engine V1.4.1 schema or compatible)
    db_candidates = [
        library_db,
        Path(os.environ["ARTFOLIO_ARTWORK_LIBRARY_DB"]) if os.environ.get("ARTFOLIO_ARTWORK_LIBRARY_DB") else None,
        Path(__file__).resolve().parents[1] / "data/knowledge_engine_v1_4_1/artfolio_knowledge_v1_4_1.sqlite3",
    ]
    db_path = next((p for p in db_candidates if p is not None and p.is_file()), None)
    if db_path is not None and tokens:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            target_table = next((name for name in ("normalized_artworks", "artworks") if name in tables), None)
            if target_table:
                rows_fetched = []
                # Prefer FTS5 + BM25 when indexed (20-50x faster & relevance-ranked)
                if target_table == "normalized_artworks" and "artworks_fts" in tables:
                    fts_terms = [re.sub(r"[^a-zA-Z0-9]", "", tok) for tok in tokens[:6]]
                    fts_terms = [t for t in fts_terms if len(t) >= 3]
                    if fts_terms:
                        fts_query = " OR ".join(f'"{t}"*' for t in fts_terms)
                        cols_n = {row[1] for row in conn.execute("PRAGMA table_info(normalized_artworks)")}
                        order_expr = (
                            "(bm25(artworks_fts) - COALESCE(n.curator_score, 0) * 0.04)"
                            if "curator_score" in cols_n
                            else "bm25(artworks_fts)"
                        )
                        tier_guard = (
                            (
                                "AND n.archive_tier = 'publish_ready' "
                                if publish_ready_only
                                else "AND COALESCE(n.archive_tier, 'research_only') NOT IN ('broken_image', 'low_quality_excluded', 'duplicate_shadow') "
                            )
                            if "archive_tier" in cols_n
                            else ""
                        )
                        fts_sql = (
                            "SELECT n.* FROM artworks_fts f "
                            "JOIN normalized_artworks n ON n.canonical_id = f.canonical_id "
                            "WHERE artworks_fts MATCH ? "
                            "AND n.rights_state = 'verified_open_usable' "
                            "AND n.work_copyright_status = 'public_domain' "
                            "AND n.image_license IN ('CC0-1.0', 'PDM-1.0', 'OPEN_ACCESS') "
                            f"{tier_guard}"
                            f"ORDER BY {order_expr} LIMIT ?"
                        )
                        try:
                            rows_fetched = list(conn.execute(fts_sql, [fts_query, limit]))
                        except Exception:
                            rows_fetched = []

                if not rows_fetched:
                    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({target_table})")}
                    text_cols = [c for c in ("title", "artist", "artist_name", "culture", "medium", "description", "style_or_period", "classification", "subjects_json", "movement_style", "cultural_origin", "origin_place") if c in cols]
                    if text_cols:
                        where_parts: list[str] = []
                        params: list[str] = []
                        for tok in tokens[:5]:
                            sub = " OR ".join(f"LOWER(COALESCE({c}, '')) LIKE ?" for c in text_cols)
                            where_parts.append(f"({sub})")
                            params.extend([f"%{tok}%"] * len(text_cols))
                        sql = f"SELECT * FROM {target_table} WHERE (" + " OR ".join(where_parts) + ")"
                        if target_table == "normalized_artworks":
                            sql += " AND rights_state = 'verified_open_usable'"
                            sql += " AND work_copyright_status = 'public_domain'"
                            sql += " AND image_license IN ('CC0-1.0', 'PDM-1.0', 'OPEN_ACCESS')"
                            if "archive_tier" in cols:
                                if publish_ready_only:
                                    sql += " AND archive_tier = 'publish_ready'"
                                else:
                                    sql += " AND COALESCE(archive_tier, 'research_only') NOT IN ('broken_image', 'low_quality_excluded', 'duplicate_shadow')"
                        sql += " ORDER BY (" + " + ".join(f"CASE WHEN {part} THEN 1 ELSE 0 END" for part in where_parts)
                        sql += ") DESC, canonical_id LIMIT ?" if "canonical_id" in cols else ") DESC LIMIT ?"
                        params = params + params
                        params.append(limit)  # type: ignore[arg-type]
                        rows_fetched = list(conn.execute(sql, params))

                enrichment = (
                    _load_trusted_enrichment(conn, [str(dict(r).get("canonical_id") or "") for r in rows_fetched])
                    if target_table == "normalized_artworks"
                    else {}
                )
                for row in rows_fetched:
                    if target_table == "normalized_artworks":
                        rec = _normalize_sqlite_artwork_row(dict(row), cache_dirs=cache_dirs)
                        merge_enrichment(rec, enrichment.get(str(dict(row).get("canonical_id") or "")))
                    else:
                        rec = _to_artwork_dict(dict(row))
                        rec["library_origin"] = "sqlite"
                    cid = _artwork_id(rec)
                    if cid and cid not in seen_ids:
                        seen_ids.add(cid)
                        results.append(rec)
            conn.close()
        except Exception as exc:
            logger.warning("Local SQLite library query skipped (%s): %s", db_path, exc)

    # 2) Local pool_index.json (only rows matching topic query tokens)
    p_idx = pool_index_path or Path("data/pool/pool_index.json")
    if include_pool_index and p_idx.is_file() and tokens:
        try:
            payload = json.loads(p_idx.read_text(encoding="utf-8"))
            rows = payload.get("artworks", []) if isinstance(payload, dict) else []
            for raw in rows:
                if not isinstance(raw, dict):
                    continue
                rec = _to_artwork_dict(raw)
                artist = normalize_text(str(rec.get("artist_name") or rec.get("artist") or ""))
                blob = f"{_metadata_search_blob(rec)} {artist}"
                if not any(tok in blob for tok in tokens):
                    continue
                cid = _artwork_id(rec)
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    results.append(rec)
        except Exception as exc:
            logger.warning("Local pool_index.json read skipped: %s", exc)

    return results


def _fetch_live_candidates_for_topic(
    topic: Mapping[str, Any],
    *,
    per_query_limit: int = 10,
    deadline_monotonic: float | None = None,
) -> list[dict[str, Any]]:
    """Fetch public-domain candidates via existing museum adapters concurrently."""
    import time
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    from src.museums import (
        AICAdapter,
        ClevelandAdapter,
        EuropeanaAdapter,
        MetAdapter,
        MiaAdapter,
        RijksmuseumAdapter,
        SMKAdapter,
        SmithsonianAdapter,
        VAMAdapter,
        WellcomeAdapter,
    )

    adapter_map = {
        "met": MetAdapter,
        "aic": AICAdapter,
        "cleveland": ClevelandAdapter,
        "rijksmuseum": RijksmuseumAdapter,
        "smk": SMKAdapter,
        "mia": MiaAdapter,
        "vam": VAMAdapter,
        "wellcome": WellcomeAdapter,
        "smithsonian": SmithsonianAdapter,
        "europeana": EuropeanaAdapter,
    }

    criteria = topic.get("selection_criteria") or {}
    queries = list(criteria.get("search_queries") or ())
    if not queries:
        if criteria.get("artist"):
            queries = [str(criteria["artist"])]
        elif criteria.get("exact_year"):
            queries = [str(criteria["exact_year"])]
        else:
            queries = [str(topic.get("title_en") or "painting")]

    sources = list(topic.get("potential_sources") or ("aic", "cleveland", "met", "rijksmuseum"))
    tasks: list[tuple[str, Any, str]] = []
    for source_id in sources:
        adapter_cls = adapter_map.get(str(source_id).strip().lower())
        if adapter_cls is None:
            continue
        adapter = adapter_cls()
        if adapter.unavailable_reason():
            continue
        for query in queries[:2]:
            tasks.append((str(source_id), adapter, str(query)))

    if not tasks:
        return []

    fetch_deadline = time.monotonic() + 28.0
    if deadline_monotonic is not None:
        fetch_deadline = min(fetch_deadline, deadline_monotonic)

    def _run_one(item: tuple[str, Any, str]) -> list[dict[str, Any]]:
        source_id, adapter, query = item
        if time.monotonic() >= fetch_deadline:
            return []
        try:
            rows = adapter.fetch_candidates(limit=per_query_limit, query=query)
            return [_to_artwork_dict(aw) for aw in rows]
        except Exception as exc:
            logger.warning("Adapter %s failed for query %r: %s", source_id, query, exc)
            return []

    fetched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    max_workers = min(6, len(tasks))
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        pending = {pool.submit(_run_one, task) for task in tasks}
        while pending:
            remaining = fetch_deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=min(5.0, remaining), return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    batch = fut.result(timeout=0)
                except Exception:
                    continue
                for record in batch:
                    cid = _artwork_id(record)
                    if cid and cid not in seen_ids:
                        seen_ids.add(cid)
                        fetched.append(record)
            if len(fetched) >= 24:
                break
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return fetched


_TIER_SCORE: dict[str, float] = {"primary": 200.0, "secondary": 100.0}


def _tier_rank(item: Mapping[str, Any]) -> int:
    return 0 if item.get("curatorial_tier") == "primary" else 1


def _qualify_candidates(
    topic: Mapping[str, Any],
    raw_candidates: Sequence[Mapping[str, Any] | NormalizedArtwork],
    *,
    excluded_ids: set[str],
    cache_dir: Path | None,
    allow_download: bool,
    rejected_log: list[dict[str, Any]] | None = None,
    trust_topic_fit: bool = False,
) -> tuple[list[tuple[float, dict[str, Any]]], Counter[str]]:
    """``trust_topic_fit`` (pinned works of a work-first topic, owner decision 2026-12-16,
    backlog #298) skips only the checks derived from the topic's title words (culture,
    technique, title period, metadata evidence): the spec writer's review judged the fit on
    the images. Rights, artist id, credit date, exclusions and image checks still apply."""
    from src.topic_constraints import derive_topic_constraints

    criteria = topic.get("selection_criteria") or {}
    req_artist = criteria.get("artist")
    req_exact_year = criteria.get("exact_year")
    # Round 3: culture, technique/support and title period are hard constraints.
    constraints = derive_topic_constraints(topic)
    req_year_range = criteria.get("year_range") or constraints.year_range
    medium_hints = [normalize_text(m) for m in (criteria.get("medium_hints") or ()) if normalize_text(m)]

    rejected: Counter[str] = Counter()
    qualified: list[tuple[float, dict[str, Any]]] = []
    seen_ids: set[str] = set()

    for raw in raw_candidates:
        item = _to_artwork_dict(raw)
        cid = _artwork_id(item)
        if not cid or cid in excluded_ids or cid in seen_ids:
            rejected["excluded_or_duplicate"] += 1
            continue
        seen_ids.add(cid)

        if not is_public_domain_candidate(item):
            rejected["rights_not_public_domain"] += 1
            continue

        if has_unresolved_artist_id(item):
            # Walters rows carry a constituent id ("4486", "7053|18143") instead of a name;
            # the credit would show the number to viewers.
            rejected["unresolved_artist_id"] += 1
            continue

        if not has_credit_date(item):
            # Preflight requires a year in every credit (missing_credit_metadata:year); an
            # undated work would block the whole package after paid copy (follow-up 2026-12-09).
            rejected["missing_credit_date"] += 1
            continue

        if req_artist and not matches_artist_criteria(
            item.get("artist_name") or item.get("artist"), str(req_artist)
        ):
            rejected["artist_mismatch"] += 1
            continue

        culture_verdict = None if trust_topic_fit else constraints.culture_verdict(item)
        if culture_verdict:
            rejected[culture_verdict] += 1
            continue

        if not trust_topic_fit and not constraints.medium_ok(item):
            rejected["technique_mismatch"] += 1
            continue

        if req_exact_year is not None and not matches_exact_year(item, int(req_exact_year)):
            rejected["exact_year_mismatch"] += 1
            continue

        if req_year_range and not trust_topic_fit and not matches_year_range(item, req_year_range):
            rejected["year_range_mismatch"] += 1
            continue

        evidence = evaluate_topic_evidence(item, topic)
        if not evidence.qualified and not trust_topic_fit:
            rejected["motif_keyword_mismatch"] += 1
            if evidence.rejection_reason and evidence.rejection_reason != "motif_keyword_mismatch":
                rejected[evidence.rejection_reason] += 1
            if rejected_log is not None and len(rejected_log) < 400:
                rejected_log.append({
                    **_artwork_audit_summary(item),
                    "reason_code": evidence.rejection_reason or "motif_keyword_mismatch",
                })
            continue
        matched_keywords = list(evidence.matched_keywords)

        if not _has_valid_image_spec(item):
            rejected["image_resolution_or_missing"] += 1
            continue

        if not _ensure_cached_image(item, cache_dir=cache_dir, allow_download=allow_download):
            rejected["image_download_failed"] += 1
            continue

        if evidence.qualified:
            reason_en, reason_tr = build_inclusion_reasons(item, topic, matched_keywords, evidence=evidence)
        else:  # trust_topic_fit: kept for what the image shows, as the review judged it
            reason_en = "Chosen after looking at the image; the spec review judged its fit to the topic."
            reason_tr = "Gorsele bakilarak secildi; konuya uyumunu spec incelemesi degerlendirdi."
        enriched = dict(item)
        enriched.setdefault("id", cid)
        enriched.setdefault("artwork_id", cid)
        if not enriched.get("artist"):
            enriched["artist"] = str(enriched.get("artist_name") or "").strip()
        if not enriched.get("year"):
            year_val = (
                enriched.get("date_text")
                or enriched.get("creation_date_display")
                or enriched.get("date_display")
                or enriched.get("date")
                or enriched.get("year_created")
                or ""
            )
            enriched["year"] = str(year_val).strip()
        if not enriched.get("museum"):
            enriched["museum"] = str(
                enriched.get("museum_name") or enriched.get("institution") or enriched.get("source") or ""
            ).strip()
        if not enriched.get("source_url"):
            enriched["source_url"] = str(enriched.get("artwork_url") or enriched.get("object_url") or enriched.get("url") or "").strip()
        enriched["canonical_id"] = cid
        enriched["matched_keywords"] = matched_keywords
        enriched["topic_evidence"] = evidence.to_dict()
        enriched["inclusion_reason_en"] = reason_en
        enriched["inclusion_reason_tr"] = reason_tr

        enriched["curatorial_tier"] = evidence.tier if evidence.qualified else "review_judged"
        enriched["relevance_strength"] = round(evidence.strength, 3)

        # Deterministic ranking score. Topical relevance dominates: a primary work
        # always outranks a secondary one, whatever its image quality or cache state.
        score = float(enriched.get("quality_score") or 70.0)
        score += _TIER_SCORE.get(evidence.tier, 0.0) + 20.0 * evidence.strength
        score += min(15.0, len(matched_keywords) * 5.0)
        if evidence.match_kind == "direct_object":
            score += 12.0
        elif evidence.match_kind == "comparative_painting" and "title" in evidence.evidence_sources:
            score += 8.0
        elif "title" in evidence.evidence_sources:
            score += 4.0
        semantic = (evidence.relevance or {}).get("semantic") or {}
        # Works that show what the title promises ("by Candlelight", "Trees and Dawn")
        # come first; works whose fit to the title cannot be verified come later.
        score += 10.0 * min(2, len(semantic.get("promise_hits") or ()))
        score -= 6.0 * len(semantic.get("unknowns") or ())
        med_blob = normalize_text(str(enriched.get("medium") or ""))
        if medium_hints and any(hint in med_blob for hint in medium_hints):
            score += 4.0
        w = int(enriched.get("image_width") or 0)
        h = int(enriched.get("image_height") or 0)
        if min(w, h) >= 1200:
            score += 5.0
        if enriched.get("description"):
            score += 3.0

        qualified.append((score, enriched))

    qualified.sort(key=lambda pair: (-pair[0], str(pair[1].get("canonical_id", ""))))
    return qualified, rejected


_MULTIPLE_MEDIUM_RE = re.compile(
    r"print|woodcut|woodblock|etching|engraving|lithograph|aquatint|mezzotint|drypoint|photograph|"
    r"albumen|gelatin silver|\bcast\b|bronze", re.I)


def _impression_key(item: Mapping[str, Any]) -> str | None:
    """Same title + same artist + a multiple medium (prints, casts, photographs) = one work.

    Unique objects (paintings, drawings, album leaves) keep same-title works: Rembrandt painted
    many 'Self-Portrait's; an unknown artist's 'Bowl' is many bowls.
    """
    if not _MULTIPLE_MEDIUM_RE.search(str(item.get("medium") or "")):
        return None
    artist = normalize_artist_name(str(item.get("artist_name") or item.get("artist") or ""))
    if not artist or artist in {"unknown", "unknown artist", "anonymous", "unidentified"}:
        return None
    title = re.sub(r"[^a-z0-9 ]", "", normalize_text(str(item.get("title") or "")))
    return f"{title}|{artist}" if title else None


def _collapse_print_impressions(
    qualified: list[tuple[float, dict[str, Any]]], rejected: Counter[str]
) -> list[tuple[float, dict[str, Any]]]:
    """Keep the best-ranked impression of a print; later museum copies are dropped (round 3)."""
    seen: set[str] = set()
    kept: list[tuple[float, dict[str, Any]]] = []
    for score, item in qualified:
        key = _impression_key(item)
        if key is not None and key in seen:
            rejected["duplicate_impression"] += 1
            continue
        if key is not None:
            seen.add(key)
        kept.append((score, item))
    return kept


def _finalize_curatorial_selection(
    selected: Sequence[dict[str, Any]],
    *,
    profile: Any,
    effective_min: int,
    effective_target: int,
    qualified_counts: Counter[Any],
    rejected_log: Sequence[Mapping[str, Any]],
    image_failures: int = 0,
) -> tuple[list[dict[str, Any]], bool, list[str], dict[str, Any], dict[str, Any] | None]:
    """Put the strongest primary work first (cover slot) and enforce curatorial make-up.

    A selection is sufficient only when it has enough works, the cover slot holds a
    primary work, and primary works make up at least half of the carousel. Missing
    works are reported, never replaced with off-topic filler.
    """
    from src.curatorial_relevance import (
        assess_artwork_relevance,
        cover_suitability,
        required_primary_count,
    )

    items = [dict(item) for item in selected]
    primaries = [item for item in items if item.get("curatorial_tier") == "primary"]
    secondaries = [item for item in items if item.get("curatorial_tier") != "primary"]
    cover: dict[str, Any] | None = None
    if primaries:
        cover = max(
            primaries,
            key=lambda it: (
                cover_suitability(it, assess_artwork_relevance(it, profile), profile),
                -primaries.index(it),
            ),
        )
        primaries.remove(cover)
        cover["cover_selection_reason_en"] = (
            "Chosen as cover: strongest primary evidence for the topic, then image quality and 4:5 crop fit."
        )
        cover["cover_selection_reason_tr"] = (
            "Kapak secimi: konuya en guclu birincil kanit, ardindan gorsel kalite ve 4:5 kadraj uyumu."
        )
    final = ([cover] if cover else []) + primaries + secondaries

    total = len(final)
    need_total = max(effective_min, 1)
    need_primary = required_primary_count(max(total, need_total))
    n_primary = (1 if cover else 0) + len(primaries)
    notes: list[str] = []
    problems: list[str] = []
    if total < need_total:
        problems.append("not_enough_relevant_works")
        notes.append(
            f"Insufficient verified artworks: found {total} topic-relevant works, required at least {need_total}. "
            "No filler added."
        )
    if cover is None:
        problems.append("no_primary_cover_candidate")
        notes.append("No primary work available for the cover slot; a cover must depict the topic's subject.")
    if n_primary < need_primary:
        problems.append("primary_share_below_half")
        notes.append(
            f"Only {n_primary} primary works; at least {need_primary} are required so the carousel stays on topic."
        )
    sufficient = not problems
    composition = {
        "total": total,
        "primary": n_primary,
        "secondary": len(secondaries),
        "required_total": need_total,
        "required_primary": need_primary,
        "target_total": effective_target,
        "cover_id": _artwork_id(cover) if cover else None,
        "qualified_primary_available": int(qualified_counts.get("primary", 0)),
        "qualified_secondary_available": int(qualified_counts.get("secondary", 0)),
    }
    shortfall = None
    if not sufficient:
        reason_counts = Counter(str(r.get("reason_code") or "") for r in rejected_log)
        shortfall = {
            "problems": problems,
            "missing_works": max(0, need_total - total),
            "missing_primary_works": max(0, need_primary - n_primary),
            "found_primary": n_primary,
            "found_secondary": len(secondaries),
            "image_failures": image_failures,
            "top_rejection_reasons": dict(reason_counts.most_common(5)),
            "explanation_en": (
                f"Topic needs {need_total} works with at least {need_primary} primary; the archive and the "
                f"widened search returned {n_primary} primary and {len(secondaries)} secondary works that are "
                "verifiably on topic. Off-topic filler is never used."
            ),
            "explanation_tr": (
                f"Konu icin en az {need_total} eser ve bunlarin en az {need_primary} tanesinin birincil olmasi "
                f"gerekiyor; dogrulanabilir sekilde konuyla ilgili {n_primary} birincil ve {len(secondaries)} "
                "ikincil eser bulundu. Konu disi eserle tamamlama yapilmaz."
            ),
            "manual_candidates": [_artwork_audit_summary(item) | {"tier": item.get("curatorial_tier")} for item in final],
        }
    return final, sufficient, notes, composition, shortfall


def select_artworks_for_topic(topic: Mapping[str, Any], **kwargs: Any) -> SelectionResult:
    """Select verified artworks strictly matching a topic (see ``_select_artworks_for_topic``).

    K9 (PREF-025): an "across cultures" topic whose selection spans fewer than 3 cultural regions
    is a shortfall, never a filled package.
    """
    from src.topic_constraints import cultural_region, derive_topic_constraints

    result = _select_artworks_for_topic(topic, **kwargs)
    min_regions = derive_topic_constraints(topic).min_regions
    if not min_regions or kwargs.get("pinned_ids") is not None:
        return result
    regions = sorted({r for r in (cultural_region(item) for item in result.selected) if r})
    if len(regions) >= min_regions:
        return result
    shortfall = dict(result.shortfall or {})
    shortfall["cross_cultural_regions"] = {"required": min_regions, "found": regions}
    return replace(result, sufficient=False, shortfall=shortfall,
                   notes=(*result.notes, f"cross_cultural_regions:{len(regions)}<{min_regions}"))


def _spread_regions(ordered: list[dict[str, Any]], target: int, min_regions: int) -> list[dict[str, Any]]:
    """K9: bring the best work of a missing cultural region into the first ``target`` slots,
    replacing the weakest work of the most represented (or unknown) region."""
    from src.topic_constraints import cultural_region

    ordered = list(ordered)
    while True:
        head = ordered[:target]
        counts = Counter(cultural_region(item) for item in head)
        present = {r for r in counts if r}
        if len(present) >= min_regions:
            return ordered
        newcomer = next((i for i in range(target, len(ordered))
                         if cultural_region(ordered[i]) and cultural_region(ordered[i]) not in present), None)
        if newcomer is None:
            return ordered
        crowded = max(counts, key=lambda r: (r is None, counts[r]))
        if crowded is not None and counts[crowded] < 2:
            return ordered  # every slot already holds a distinct region
        victim = max(i for i in range(len(head)) if cultural_region(head[i]) == crowded)
        ordered[victim], ordered[newcomer] = ordered[newcomer], ordered[victim]


def _select_artworks_for_topic(
    topic: Mapping[str, Any],
    *,
    candidates: Sequence[Mapping[str, Any] | NormalizedArtwork] | None = None,
    fetch_live: bool = False,
    download_images: bool = False,
    excluded_ids: set[str] | None = None,
    min_works: int = 4,
    target_works: int = 6,
    cache_dir: Path | None = None,
    fallback_count: int = DEFAULT_FALLBACK_COUNT,
    pinned_ids: Sequence[str] | None = None,
    prefer_cached: bool = False,
    validate_local_images: bool = False,
    cache_dirs: Sequence[Path] = (),
) -> SelectionResult:
    """Select verified artworks strictly matching a topic with pre-selected fallbacks in automatic mode."""
    topic_id = str(topic.get("topic_id") or "untitled_topic").strip()
    criteria = topic.get("selection_criteria") or {}
    effective_min = max(1, int(criteria.get("min_works", min_works)))
    effective_target = max(effective_min, int(criteria.get("target_works", target_works)))
    if min_works != 4:
        effective_min = max(1, int(min_works))
    if target_works != 6:
        effective_target = max(effective_min, int(target_works))
    effective_target = max(effective_min, effective_target)
    effective_fallback_count = max(0, int(fallback_count))

    pool: list[Mapping[str, Any] | NormalizedArtwork] = list(candidates or ())
    if fetch_live:
        pool.extend(_fetch_live_candidates_for_topic(topic))

    rejected_log: list[dict[str, Any]] = []
    qualified, rejected = _qualify_candidates(
        topic,
        pool,
        excluded_ids=set(excluded_ids or ()),
        cache_dir=cache_dir,
        allow_download=False,
        rejected_log=rejected_log,
        trust_topic_fit=pinned_ids is not None and topic.get("category") == "work_first",
    )

    should_download = (fetch_live or download_images) and cache_dir is not None
    should_validate = should_download or validate_local_images

    if prefer_cached:
        ranked_with_cache: list[tuple[int, float, int, str, dict[str, Any]]] = []
        for score, item in qualified:
            ok_local, _ = _ensure_cached_image_with_reason(
                item,
                cache_dir=cache_dir,
                allow_download=False,
                cache_dirs=cache_dirs,
                require_valid_local=True,
            )
            if not ok_local and should_validate and not should_download:
                # Offline: a work without a valid cached image can never be used, so it is
                # not a candidate at all (not a ranking question).
                rejected["image_not_cached_offline"] += 1
                continue
            ranked_with_cache.append((_tier_rank(item), -score, 0 if ok_local else 1, _artwork_id(item), item))
        # Order: relevance tier, then topical score, then cache availability, then id.
        # Cache availability only breaks exact score ties; it never pushes a cached but
        # weaker work ahead of a stronger uncached one. A failed download falls to the
        # next candidate in this same order (pre-selected fallbacks below).
        ranked_with_cache.sort(key=lambda entry: (entry[0], entry[1], entry[2], entry[3]))
        qualified = [(-entry[1], entry[4]) for entry in ranked_with_cache]

    if pinned_ids is None:
        qualified = _collapse_print_impressions(qualified, rejected)

    # Explicitly pinned/manual selections are never silently replaced with fallbacks.
    if pinned_ids is not None:
        ordered_pinned = [str(aid).strip() for aid in pinned_ids if str(aid).strip()]
        by_id = {_artwork_id(item): item for _, item in qualified}
        selected: list[dict[str, Any]] = []
        failed_candidates: list[dict[str, Any]] = []
        notes: list[str] = []
        seen_pinned: set[str] = set()
        for slot_idx, aid in enumerate(ordered_pinned):
            if aid in seen_pinned:
                notes.append(f"Duplicate pinned artwork ID: {aid}")
                continue
            seen_pinned.add(aid)
            item = by_id.get(aid)
            if item is None:
                failed_candidates.append({
                    "canonical_id": aid,
                    "role": "pinned",
                    "slot_index": slot_idx,
                    "reason_code": "ineligible_or_missing",
                    "reason": "Pinned artwork is missing or failed topic/rights eligibility",
                })
                continue
            if should_download:
                ok, reason = _ensure_cached_image_with_reason(item, cache_dir=cache_dir, allow_download=True)
                if not ok:
                    rejected["image_download_failed"] += 1
                    reason_code, reason_text = _normalize_failure_reason(reason)
                    failed_candidates.append({
                        **_artwork_audit_summary(item),
                        "role": "pinned",
                        "slot_index": slot_idx,
                        "reason_code": reason_code,
                        "reason": reason_text,
                    })
                    continue
            selected.append(item)
        if failed_candidates:
            failed_summary = ", ".join(f"{f['canonical_id']} ({f['reason']})" for f in failed_candidates)
            notes.append(
                f"Explicitly pinned manual selection cannot be silently replaced; failed artworks: {failed_summary}."
            )
        sufficient = not failed_candidates and len(selected) == len(ordered_pinned) and len(selected) >= effective_min
        return SelectionResult(
            topic_id=topic_id,
            sufficient=sufficient,
            selected=tuple(selected),
            rejected_counts=dict(rejected),
            min_works=effective_min,
            target_works=effective_target,
            notes=tuple(notes),
            fallbacks=(),
            replacements=(),
            failed_candidates=tuple(failed_candidates),
            fallbacks_exhausted=False,
        )

    # Order qualified candidates: prefer artist diversity first (unless single-artist focus)
    is_artist_focus = bool(criteria.get("artist"))
    ordered_candidates: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    artist_counts: Counter[str] = Counter()
    seen_ordered_ids: set[str] = set()
    seen_ordered_urls: set[str] = set()

    # Comparative and cross-cultural topics must actually compare: no single region
    # may fill more than half of the carousel while other regions have candidates.
    category = str(topic.get("category") or "").strip().lower()
    balance_regions = category in {"comparative_art", "cross_cultural_dialogue"} and not is_artist_focus
    region_cap = max(1, -(-int(effective_target) // 2)) if balance_regions else 0
    region_counts: Counter[str] = Counter()

    from src.curatorial_relevance import build_topic_profile as _build_profile
    from src.curatorial_semantics import comparison_side

    _sides = tuple(getattr(_build_profile(topic).semantics, "comparison_sides", ()) or ())
    if _sides:
        # "Dutch Precision vs French Softness": balance the named sides, not broad regions.
        balance_regions = not is_artist_focus

    def _region(item: Mapping[str, Any]) -> str:
        if _sides:
            return comparison_side(item, _sides) or "unsided"
        return str(
            item.get("context_region") or item.get("region") or item.get("context_culture")
            or item.get("culture") or item.get("museum") or ""
        ).strip().lower()

    for tier_rank in (0, 1):
        deferred = []
        for _, item in qualified:
            if _tier_rank(item) != tier_rank:
                continue
            cid = _artwork_id(item)
            img_url = str(item.get("image_url") or "").strip()
            if not cid or cid in seen_ordered_ids or (img_url and img_url in seen_ordered_urls):
                rejected["excluded_or_duplicate"] += 1
                continue
            seen_ordered_ids.add(cid)
            if img_url:
                seen_ordered_urls.add(img_url)
            norm_artist = normalize_artist_name(str(item.get("artist_name") or item.get("artist") or ""))
            if not is_artist_focus and artist_counts[norm_artist] >= 1:
                deferred.append(item)
                continue
            if balance_regions and region_counts[_region(item)] >= region_cap:
                deferred.append(item)
                continue
            ordered_candidates.append(item)
            artist_counts[norm_artist] += 1
            region_counts[_region(item)] += 1
        # Same-artist works wait until every other artist in the tier had a turn,
        # but they still rank above every work of a weaker tier.
        ordered_candidates.extend(deferred)

    from src.curatorial_relevance import build_topic_profile
    from src.topic_constraints import derive_topic_constraints

    _min_regions = derive_topic_constraints(topic).min_regions
    if _min_regions:
        ordered_candidates = _spread_regions(ordered_candidates, effective_target, _min_regions)

    profile = build_topic_profile(topic)
    qualified_counts = Counter(item.get("curatorial_tier") for item in ordered_candidates)

    # Pre-select primary targets and 2-3 eligible fallback candidates for automatic mode.
    planned_primary = ordered_candidates[:effective_target]
    primary_ids = {_artwork_id(item) for item in planned_primary}
    primary_urls = {str(item.get("image_url") or "").strip() for item in planned_primary if item.get("image_url")}
    planned_fallbacks: list[dict[str, Any]] = []
    for cand in ordered_candidates[effective_target:]:
        if len(planned_fallbacks) >= effective_fallback_count:
            break
        cid = _artwork_id(cand)
        img_url = str(cand.get("image_url") or "").strip()
        if cid in primary_ids or (img_url and img_url in primary_urls):
            continue
        if not _has_eligible_fallback_source(cand):
            continue
        planned_fallbacks.append(cand)
        primary_ids.add(cid)
        if img_url:
            primary_urls.add(img_url)

    if not should_validate:
        final, sufficient, notes, composition, shortfall = _finalize_curatorial_selection(
            planned_primary,
            profile=profile,
            effective_min=effective_min,
            effective_target=effective_target,
            qualified_counts=qualified_counts,
            rejected_log=rejected_log,
        )
        return SelectionResult(
            profile=profile.to_dict(),
            composition=composition,
            rejected_candidates=tuple(rejected_log[:40]),
            shortfall=shortfall,
            topic_id=topic_id,
            sufficient=sufficient,
            selected=tuple(final),
            rejected_counts=dict(rejected),
            min_works=effective_min,
            target_works=effective_target,
            notes=tuple(notes),
            fallbacks=tuple(planned_fallbacks),
            replacements=(),
            failed_candidates=(),
            fallbacks_exhausted=False,
        )

    # Active download/validation mode: replace failed/invalid primaries ONLY from pre-selected fallbacks.
    fallback_queue = list(planned_fallbacks)
    selected = []
    replacements: list[dict[str, Any]] = []
    failed_candidates = []
    used_ids: set[str] = set()
    used_urls: set[str] = set()
    fallbacks_exhausted = False

    if should_download:
        with stage("image_prep"):
            _prefetch_images(planned_primary, cache_dir=cache_dir, cache_dirs=cache_dirs)

    for slot_idx, primary_item in enumerate(planned_primary):
        ok, reason = _ensure_cached_image_with_reason(
            primary_item,
            cache_dir=cache_dir,
            allow_download=should_download,
            cache_dirs=cache_dirs,
            require_valid_local=validate_local_images,
        )
        if ok:
            cid = _artwork_id(primary_item)
            img_url = str(primary_item.get("image_url") or "").strip()
            used_ids.add(cid)
            if img_url:
                used_urls.add(img_url)
            selected.append(primary_item)
            continue

        rejected["image_download_failed"] += 1
        reason_code, reason_text = _normalize_failure_reason(reason)
        failed_candidates.append({
            **_artwork_audit_summary(primary_item),
            "role": "primary",
            "slot_index": slot_idx,
            "reason_code": reason_code,
            "reason": reason_text,
        })

        replaced = False
        while fallback_queue:
            fb_item = fallback_queue.pop(0)
            fb_id = _artwork_id(fb_item)
            fb_url = str(fb_item.get("image_url") or "").strip()
            if fb_id in used_ids or (fb_url and fb_url in used_urls):
                continue
            fb_ok, fb_reason = _ensure_cached_image_with_reason(
                fb_item,
                cache_dir=cache_dir,
                allow_download=should_download,
                cache_dirs=cache_dirs,
                require_valid_local=validate_local_images,
            )
            if fb_ok:
                replacement_record = {
                    "slot_index": slot_idx,
                    "replaced_artwork": _artwork_audit_summary(primary_item),
                    "selected_artwork": _artwork_audit_summary(fb_item),
                    "reason_code": reason_code,
                    "reason": reason_text,
                }
                fb_item["fallback_replacement"] = replacement_record
                used_ids.add(fb_id)
                if fb_url:
                    used_urls.add(fb_url)
                selected.append(fb_item)
                replacements.append(replacement_record)
                replaced = True
                break
            rejected["image_download_failed"] += 1
            fb_code, fb_text = _normalize_failure_reason(fb_reason)
            failed_candidates.append({
                **_artwork_audit_summary(fb_item),
                "role": "fallback",
                "slot_index": slot_idx,
                "reason_code": fb_code,
                "reason": fb_text,
            })

        if not replaced:
            fallbacks_exhausted = True

    final, sufficient, notes, composition, shortfall = _finalize_curatorial_selection(
        selected,
        profile=profile,
        effective_min=effective_min,
        effective_target=effective_target,
        qualified_counts=qualified_counts,
        rejected_log=rejected_log,
        image_failures=len(failed_candidates),
    )
    if not sufficient and fallbacks_exhausted:
        failed_list = ", ".join(f"{f['canonical_id']} ({f['reason']})" for f in failed_candidates)
        notes.insert(
            0,
            f"Pre-selected fallback artworks exhausted ({len(planned_fallbacks)} available) for topic '{topic_id}': "
            f"obtained {len(selected)} of {effective_min} required usable works. Failed: {failed_list}.",
        )

    return SelectionResult(
        profile=profile.to_dict(),
        composition=composition,
        rejected_candidates=tuple(rejected_log[:40]),
        shortfall=shortfall,
        topic_id=topic_id,
        sufficient=sufficient,
        selected=tuple(final),
        rejected_counts=dict(rejected),
        min_works=effective_min,
        target_works=effective_target,
        notes=tuple(notes),
        fallbacks=tuple(planned_fallbacks),
        replacements=tuple(replacements),
        failed_candidates=tuple(failed_candidates),
        fallbacks_exhausted=fallbacks_exhausted,
    )


def suggest_replacement_artwork(
    topic: Mapping[str, Any],
    *,
    current_ids: set[str],
    candidates: Sequence[Mapping[str, Any] | NormalizedArtwork],
    excluded_ids: set[str] | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Suggest the strongest single qualified replacement artwork for Studio Collection Builder."""
    blocked_ids = set(current_ids) | set(excluded_ids or ())
    qualified, _ = _qualify_candidates(
        topic,
        candidates,
        excluded_ids=blocked_ids,
        cache_dir=cache_dir,
        allow_download=False,
    )
    if not qualified:
        return None
    return qualified[0][1]
