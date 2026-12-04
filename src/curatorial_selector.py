"""Topic-first artwork selection engine with strict provenance, date, motif, and rights gates."""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.editorial_memory import normalize_text
from src.models import NormalizedArtwork
from src.museum_pool import (
    VERIFIED_RIGHTS_STATUSES,
    _download_verified_image,
    normalize_artist_name,
)

logger = logging.getLogger(__name__)

MIN_HIGH_RES_SHORT_EDGE = 600

_APPROXIMATE_DATE_RE = re.compile(
    r"(?:\bca\.?\b|\bc\.?\s*\d|\bcirca\b|\babout\b|\bapprox\.?\b|\bprobably\b|"
    r"\bbefore\b|\bafter\b|\bearly\b|\bmid\b|\blate\b|\bcentury\b|\bcenturies\b|\?)",
    re.IGNORECASE,
)
_YEAR_RANGE_RE = re.compile(r"\b\d{4}\s*[-–—/]\s*\d{2,4}\b|\b\d{4}s\b")
_FOUR_DIGIT_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")

_FOLLOWER_PREFIX_RE = re.compile(
    r"^(?:after|follower of|school of|workshop of|circle of|manner of|style of|attributed to|studio of|imitator of)\b",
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


@dataclass(frozen=True)
class SelectionResult:
    topic_id: str
    sufficient: bool
    selected: tuple[dict[str, Any], ...]
    rejected_counts: dict[str, int] = field(default_factory=dict)
    min_works: int = 4
    target_works: int = 6
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_id": self.topic_id,
            "sufficient": self.sufficient,
            "selected": [dict(item) for item in self.selected],
            "rejected_counts": dict(self.rejected_counts),
            "min_works": self.min_works,
            "target_works": self.target_works,
            "notes": list(self.notes),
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
    if _APPROXIMATE_DATE_RE.search(text) or _YEAR_RANGE_RE.search(text):
        return None
    years = _FOUR_DIGIT_YEAR_RE.findall(text)
    if len(years) != 1:
        return None
    return int(years[0])


def parse_year_span(date_str: Any) -> tuple[int, int] | None:
    """Parse a single year or year range (start, end) for bounded period checks."""
    if isinstance(date_str, int) and 1000 <= date_str <= 2029:
        return (date_str, date_str)
    text = str(date_str or "").strip()
    if not text:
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


def matches_artist_criteria(candidate_artist: Any, required_artist: str) -> bool:
    """Strict artist match supporting 'Last, First' and full-name checks while rejecting followers."""
    raw = str(candidate_artist or "").strip()
    if not raw or _FOLLOWER_PREFIX_RE.search(raw):
        return False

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


def find_matched_keywords(item: Mapping[str, Any], required_keywords: Sequence[str]) -> list[str]:
    """Return all required keywords present in the artwork's verified metadata text."""
    blob = _metadata_search_blob(item)
    if not blob:
        return []
    matched: list[str] = []
    for kw in required_keywords:
        norm_kw = normalize_text(kw)
        if not norm_kw:
            continue
        if re.search(rf"\b{re.escape(norm_kw)}(?:s|es|ed|ing)?\b", blob):
            matched.append(str(kw))
    return matched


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


def _ensure_cached_image(
    item: dict[str, Any],
    *,
    cache_dir: Path | None,
    allow_download: bool,
) -> bool:
    """Reuse cached local image when present; optionally download via museum_pool helper."""
    if cache_dir is None:
        return True

    existing = item.get("local_path") or item.get("image_path")
    if existing and Path(str(existing)).is_file():
        item["local_path"] = str(Path(str(existing)))
        return True

    cid = re.sub(r"[^a-zA-Z0-9_.-]+", "_", _artwork_id(item))
    dest = Path(cache_dir) / f"{cid}.jpg"
    if dest.is_file() and dest.stat().st_size > 0:
        item["local_path"] = str(dest)
        return True

    image_url = str(item.get("image_url") or "").strip()
    if not allow_download or not image_url:
        return True

    dest.parent.mkdir(parents=True, exist_ok=True)
    ok, w, h = _download_verified_image(image_url, dest)
    if not ok:
        return False
    item["local_path"] = str(dest)
    item["image_width"] = w
    item["image_height"] = h
    return True


def build_inclusion_reasons(
    item: Mapping[str, Any],
    topic: Mapping[str, Any],
    matched_keywords: Sequence[str],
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
        tr_parts.append(f"{artist} imzali dogrulanmis eser")
    if criteria.get("exact_year"):
        yr = criteria["exact_year"]
        en_parts.append(f"Dated precisely to {yr}")
        tr_parts.append(f"Kesin olarak {yr} yilina tarihleniyor")
    elif criteria.get("year_range"):
        start_y, end_y = criteria["year_range"]
        if date_display:
            en_parts.append(f"Dated {date_display}, within the {start_y}-{end_y} span")
            tr_parts.append(f"{date_display} tarihli, {start_y}-{end_y} araliginda yer aliyor")
        else:
            en_parts.append(f"Falls within the {start_y}-{end_y} period")
            tr_parts.append(f"{start_y}-{end_y} donem araligina giriyor")
    elif date_display:
        en_parts.append(f"Dated {date_display}")
        tr_parts.append(f"{date_display} tarihli")

    if matched_keywords:
        kw_str = ", ".join(matched_keywords[:3])
        en_parts.append(f"Metadata documents the motif: {kw_str}")
        tr_parts.append(f"Eser kaydinda gecen motifler: {kw_str}")

    if medium:
        en_parts.append(f"Medium: {medium}")
        tr_parts.append(f"Teknik: {medium}")

    en_parts.append(f"Public-domain record from {museum}")
    tr_parts.append(f"{museum} koleksiyonundan kamu mali kayit")

    reason_en = ". ".join(en_parts).replace("\u2014", " - ") + "."
    reason_tr = ". ".join(tr_parts) + "."
    return reason_en, reason_tr


def _fetch_live_candidates_for_topic(topic: Mapping[str, Any], *, per_query_limit: int = 20) -> list[dict[str, Any]]:
    """Fetch public-domain candidates via existing museum adapters without duplicating HTTP logic."""
    from src.museums import (
        AICAdapter,
        ClevelandAdapter,
        EuropeanaAdapter,
        MetAdapter,
        RijksmuseumAdapter,
        SmithsonianAdapter,
    )

    adapter_map = {
        "met": MetAdapter,
        "aic": AICAdapter,
        "cleveland": ClevelandAdapter,
        "rijksmuseum": RijksmuseumAdapter,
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

    sources = list(topic.get("potential_sources") or ("met", "aic", "cleveland"))
    fetched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for source_id in sources:
        adapter_cls = adapter_map.get(str(source_id).strip().lower())
        if adapter_cls is None:
            continue
        adapter = adapter_cls()
        if adapter.unavailable_reason():
            continue
        for query in queries[:3]:
            try:
                items = adapter.fetch_candidates(limit=per_query_limit, query=str(query))
            except Exception as exc:
                logger.warning("Adapter %s failed for query %r: %s", source_id, query, exc)
                continue
            for aw in items:
                record = _to_artwork_dict(aw)
                cid = _artwork_id(record)
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    fetched.append(record)

    return fetched


def _qualify_candidates(
    topic: Mapping[str, Any],
    raw_candidates: Sequence[Mapping[str, Any] | NormalizedArtwork],
    *,
    excluded_ids: set[str],
    cache_dir: Path | None,
    allow_download: bool,
) -> tuple[list[tuple[float, dict[str, Any]]], Counter[str]]:
    criteria = topic.get("selection_criteria") or {}
    req_artist = criteria.get("artist")
    req_exact_year = criteria.get("exact_year")
    req_year_range = criteria.get("year_range")
    req_keywords = list(criteria.get("required_keywords") or ())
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

        if req_artist and not matches_artist_criteria(
            item.get("artist_name") or item.get("artist"), str(req_artist)
        ):
            rejected["artist_mismatch"] += 1
            continue

        if req_exact_year is not None and not matches_exact_year(item, int(req_exact_year)):
            rejected["exact_year_mismatch"] += 1
            continue

        if req_year_range and not matches_year_range(item, req_year_range):
            rejected["year_range_mismatch"] += 1
            continue

        matched_keywords: list[str] = []
        if req_keywords:
            matched_keywords = find_matched_keywords(item, req_keywords)
            if not matched_keywords:
                rejected["motif_keyword_mismatch"] += 1
                continue

        if not _has_valid_image_spec(item):
            rejected["image_resolution_or_missing"] += 1
            continue

        if not _ensure_cached_image(item, cache_dir=cache_dir, allow_download=allow_download):
            rejected["image_download_failed"] += 1
            continue

        reason_en, reason_tr = build_inclusion_reasons(item, topic, matched_keywords)
        enriched = dict(item)
        enriched.setdefault("id", cid)
        enriched.setdefault("artwork_id", cid)
        if not enriched.get("artist"):
            enriched["artist"] = str(enriched.get("artist_name") or "").strip()
        if not enriched.get("year"):
            year_val = (
                enriched.get("date_text")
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
            enriched["source_url"] = str(enriched.get("object_url") or enriched.get("url") or "").strip()
        enriched["canonical_id"] = cid
        enriched["matched_keywords"] = matched_keywords
        enriched["inclusion_reason_en"] = reason_en
        enriched["inclusion_reason_tr"] = reason_tr

        # Deterministic ranking score (quality + keyword depth + medium hint + resolution)
        score = float(enriched.get("quality_score") or 70.0)
        score += min(15.0, len(matched_keywords) * 5.0)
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


def select_artworks_for_topic(
    topic: Mapping[str, Any],
    *,
    candidates: Sequence[Mapping[str, Any] | NormalizedArtwork] | None = None,
    fetch_live: bool = False,
    excluded_ids: set[str] | None = None,
    min_works: int = 4,
    target_works: int = 6,
    cache_dir: Path | None = None,
) -> SelectionResult:
    """Select verified artworks strictly matching a topic without padding weak filler."""
    topic_id = str(topic.get("topic_id") or "untitled_topic").strip()
    criteria = topic.get("selection_criteria") or {}
    effective_min = max(1, int(criteria.get("min_works", min_works)))
    effective_target = max(effective_min, int(criteria.get("target_works", target_works)))
    if min_works != 4:
        effective_min = max(1, int(min_works))
    if target_works != 6:
        effective_target = max(effective_min, int(target_works))

    pool: list[Mapping[str, Any] | NormalizedArtwork] = list(candidates or ())
    if fetch_live:
        pool.extend(_fetch_live_candidates_for_topic(topic))

    qualified, rejected = _qualify_candidates(
        topic,
        pool,
        excluded_ids=set(excluded_ids or ()),
        cache_dir=cache_dir,
        allow_download=fetch_live,
    )

    # Prefer source/artist diversity when not a single-artist focus
    is_artist_focus = bool(criteria.get("artist"))
    selected: list[dict[str, Any]] = []
    artist_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()

    # Pass 1: maximize artist diversity (max 1 per artist unless artist_focus)
    deferred: list[dict[str, Any]] = []
    for _, item in qualified:
        if len(selected) >= effective_target:
            break
        norm_artist = normalize_artist_name(str(item.get("artist_name") or item.get("artist") or ""))
        if not is_artist_focus and artist_counts[norm_artist] >= 1:
            deferred.append(item)
            continue
        selected.append(item)
        artist_counts[norm_artist] += 1
        source_counts[str(item.get("source") or "")] += 1

    # Pass 2: fill up to target_works from remaining qualified works (never unverified filler)
    for item in deferred:
        if len(selected) >= effective_target:
            break
        selected.append(item)

    sufficient = len(selected) >= effective_min
    notes: list[str] = []
    if not sufficient:
        notes.append(
            f"Insufficient verified artworks: found {len(selected)}, required at least {effective_min}. No filler added."
        )

    return SelectionResult(
        topic_id=topic_id,
        sufficient=sufficient,
        selected=tuple(selected),
        rejected_counts=dict(rejected),
        min_works=effective_min,
        target_works=effective_target,
        notes=tuple(notes),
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
