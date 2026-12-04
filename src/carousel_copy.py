"""Bounded, source-keyed English copy; museum identity is never model-owned."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from src.carousel_caption import MAX_CAPTION_CHARS, format_carousel_caption_raw
from src.carousel_editorial import derive_carousel_editorial_facts, grounded_gemini_intro

MIN_COVER_HEADLINE_WORDS = 3
MAX_COVER_HEADLINE_WORDS = 6
MIN_HASHTAGS = 3
MAX_HASHTAGS = 5
MAX_OPENING_HOOK_CHARS = 180

_SLOP_JSON_PATH = (
    Path(__file__).resolve().parents[1] / ".agents" / "skills" / "ig-human" / "slop.json"
)
_BLOCKED_STRUCTURE_IDS = frozenset(
    {
        "not-just",
        "not-only",
        "isnt-about",
        "the-result",
        "heres-what",
        "rocket",
        "as-an-ai",
        "in-summary",
        "engagement-bait",
        "stop-scroll",
        "in-this-video",
        "emoji-bullets",
        "caps-shout",
        "follow-bait",
    }
)
_ART_EXTRA_SLOP_TERMS = (
    "timeless beauty",
    "visual symphony",
    "journey through",
    "masterpiece",
    "tapestry",
    "the artist intended",
    "symbolizes",
    "symbolises",
    "mentioned on object",
)
_FALLBACK_SLOP_TERMS = (
    "delve",
    "delve into",
    "rich tapestry",
    "timeless masterpiece",
    "breathtaking masterpiece",
    "window into the past",
    "invites the viewer",
    "draws the viewer in",
    "speaks volumes",
    "transcends time",
    "masterful use of",
    "evokes a sense of",
    "stop scrolling",
    "follow for more",
    "let that sink in",
    "breathtaking",
    "captivating",
    "stunning",
    "iconic",
    "testament to",
)
_INVISIBLE_WATERMARK_RE = re.compile(
    r"[\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e\u061c\u200e\u200f\u2063\U000e0000-\U000e007f]"
)
_URL_RE = re.compile(r"https?://", re.I)
_YEAR_RE = re.compile(r"\b(?:1[0-9]{3}|20[0-2][0-9])\b")
_BIOGRAPHICAL_CLAIM_RE = re.compile(r"\b(?:born in|died in|commissioned by)\b", re.I)
_SINGLE_HASHTAG_RE = re.compile(r"^#[A-Za-z][A-Za-z0-9_]*$")

_UNSAFE_COPY = re.compile(
    r"\u2014|mentioned on object|https?://|\b(?:timeless beauty|visual symphony|"
    r"journey through|masterpiece|tapestry|delve|the artist intended|symbolizes?|symbolises?|"
    r"commissioned by|painted in|born in|died in|centur(?:y|ies)|\d{3,4})\b",
    re.I,
)
_HASHTAGS = re.compile(r"#[A-Za-z][A-Za-z0-9_]*(?: +#[A-Za-z][A-Za-z0-9_]*){0,6}")
_THEME_STOPWORDS = {
    "a",
    "an",
    "the",
    "and",
    "of",
    "in",
    "art",
    "selection",
    "across",
    "centuries",
    "century",
    "from",
    "to",
    "through",
    "with",
    "on",
    "at",
    "by",
    "for",
    "ways",
    "how",
    "paint",
    "painted",
    "painting",
    "paintings",
    "artists",
    "works",
    "eight",
    "study",
    "sense",
}
_TITLE_STOPWORDS = {"a", "an", "the", "by", "in", "of", "on", "at", "near", "with"}
_GENERIC_TITLE_NOUNS = {
    "study",
    "moment",
    "scene",
    "view",
    "portrait",
    "figure",
    "stillness",
}
_ENGLISH_FUNCTIONS = set(
    """a an the and or but with without within through across beneath
between behind before above below against beside alongside around among towards beyond
after from at in on under over into onto of for by as to its their his her it they them
each both is are was were has have that this these those which while where who""".split()
)
_OTHER_LANGUAGE_MARKERS = set(
    """bir bu ve ile için gibi olan üzerinde içinde
der die das und ein eine einem einer ist sind mit
le la les une un des du aux avec dans sur est sont et
een het van aan bij voor op wordt werd schilderij
el los las una del con por para esta entre
della delle degli nella nello nelle degli sul sono""".split()
)


def _words(value: str) -> set[str]:
    return set(re.findall(r"[a-z]+", value.casefold()))


def _word_tokens(value: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*", value)


def _normalized(value: str) -> str:
    return " ".join(value.split()).casefold()


def _specific_materials(text: str) -> set[str]:
    return set(re.findall(r"\b(mineral|pigment)s?\b", text.casefold()))


def _dedupe_preserving_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


@lru_cache(maxsize=1)
def _load_slop_rules() -> tuple[tuple[tuple[str, re.Pattern[str]], ...], tuple[tuple[str, re.Pattern[str]], ...]]:
    terms: list[str] = list(_ART_EXTRA_SLOP_TERMS)
    structures: list[tuple[str, re.Pattern[str]]] = []

    if _SLOP_JSON_PATH.is_file():
        data = json.loads(_SLOP_JSON_PATH.read_text(encoding="utf-8"))
        for entry in data.get("words", ()):
            term = str(entry.get("find", "")).strip()
            if term:
                terms.append(term)
        for entry in data.get("phrases", ()):
            term = str(entry.get("find", "")).strip()
            if term:
                terms.append(term)
        for entry in data.get("structures", ()):
            struct_id = str(entry.get("id", "")).strip()
            pattern = str(entry.get("regex", "")).strip()
            if struct_id in _BLOCKED_STRUCTURE_IDS and pattern:
                structures.append((struct_id, re.compile(pattern)))
    else:
        terms.extend(_FALLBACK_SLOP_TERMS)

    unique_terms = _dedupe_preserving_order([t.casefold() for t in terms])
    compiled_terms = tuple(
        (term, re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.I)) for term in unique_terms
    )
    return compiled_terms, tuple(structures)


def find_surface_safety_violations(text: str) -> list[str]:
    """Return violation codes for em-dashes, invisible watermarks, and URLs."""
    violations: list[str] = []
    if "\u2014" in text:
        violations.append("em_dash_forbidden")
    if _INVISIBLE_WATERMARK_RE.search(text):
        violations.append("invisible_watermark_character")
    if _URL_RE.search(text):
        violations.append("url_in_copy")
    return _dedupe_preserving_order(violations)


def find_slop_violations(text: str) -> list[str]:
    """Return AI-slop phrase, word, and structure violations."""
    violations: list[str] = []
    compiled_terms, compiled_structures = _load_slop_rules()
    for term, pattern in compiled_terms:
        if pattern.search(text):
            violations.append(f"ai_slop:{term}")
    for struct_id, pattern in compiled_structures:
        if pattern.search(text):
            violations.append(f"ai_slop_structure:{struct_id}")
    return _dedupe_preserving_order(violations)


def find_em_dash_or_slop_violations(text: str) -> list[str]:
    """Return violation codes for em-dashes, invisible watermarks, URLs, and AI slop.

    Designed for reuse by both copy validation and carousel preflight checks.
    """
    return _dedupe_preserving_order(
        [*find_surface_safety_violations(text), *find_slop_violations(text)]
    )


def _has_unsupported_language(text: str) -> bool:
    """Catch clear language violations without pretending to certify fluency.

    Only generated prose is checked; original museum names/titles are untouched.
    Latin accents in English names remain valid. Ambiguous short titles are not
    forced through a small English vocabulary or a new paid classifier.
    """
    if any(c.isalpha() and "LATIN" not in unicodedata.name(c, "") for c in text):
        return True
    words = re.findall(r"[^\W\d_]+", text.casefold())
    english = sum(word in _ENGLISH_FUNCTIONS for word in words)
    other = sum(word in _OTHER_LANGUAGE_MARKERS for word in words)
    distinct_other = set(words) & _OTHER_LANGUAGE_MARKERS
    return other > english and len(distinct_other) >= 2


has_unsupported_language = _has_unsupported_language


@dataclass(frozen=True)
class CarouselCopyBundle:
    """Bounded English copy contract for a caption-first carousel."""

    cover_headline: str
    opening_hook: str
    narrative_paragraph: str
    closing_question: str | None = None
    hashtags: list[str] = field(default_factory=list)
    seo_keywords: list[str] = field(default_factory=list)


def _collect_grounded_years(artworks: Sequence[Mapping[str, object]]) -> set[str]:
    years: set[str] = set()
    for artwork in artworks:
        for key in ("year", "date", "title", "description", "medium", "museum"):
            value = artwork.get(key)
            if value:
                years.update(_YEAR_RE.findall(str(value)))
    return years


def _collect_artwork_text(artworks: Sequence[Mapping[str, object]], keys: tuple[str, ...]) -> str:
    parts: list[str] = []
    for artwork in artworks:
        for key in keys:
            value = artwork.get(key)
            if value:
                parts.append(str(value))
    return " ".join(parts)


def validate_editorial_copy(
    bundle: CarouselCopyBundle,
    artworks: Sequence[Mapping[str, object]],
) -> list[str]:
    """Validate a CarouselCopyBundle against Artfolio editorial and factual rules.

    Returns a list of violation codes; an empty list means valid.
    """
    violations: list[str] = []

    if not artworks:
        violations.append("artworks_empty")

    # Cover headline: required, 3-6 words, English, zero em-dash/slop.
    headline = " ".join(bundle.cover_headline.split())
    if not headline:
        violations.append("cover_headline_empty")
    else:
        headline_words = _word_tokens(headline)
        if not (MIN_COVER_HEADLINE_WORDS <= len(headline_words) <= MAX_COVER_HEADLINE_WORDS):
            violations.append("cover_headline_word_count_out_of_range")
        violations.extend(find_em_dash_or_slop_violations(bundle.cover_headline))
        if _has_unsupported_language(headline):
            violations.append("non_english_copy")

    # Opening hook: required, concise above "... more", English, zero em-dash/slop.
    hook = bundle.opening_hook.strip()
    if not hook:
        violations.append("opening_hook_empty")
    else:
        if len(" ".join(hook.split())) > MAX_OPENING_HOOK_CHARS or "\n\n" in hook:
            violations.append("opening_hook_too_long")
        violations.extend(find_em_dash_or_slop_violations(bundle.opening_hook))
        if _has_unsupported_language(hook):
            violations.append("non_english_copy")

    # Narrative paragraph: required, single concise paragraph, English, zero em-dash/slop.
    narrative = bundle.narrative_paragraph.strip()
    if not narrative:
        violations.append("narrative_paragraph_empty")
    else:
        if "\n\n" in narrative:
            violations.append("narrative_multiple_paragraphs")
        violations.extend(find_em_dash_or_slop_violations(bundle.narrative_paragraph))
        if _has_unsupported_language(narrative):
            violations.append("non_english_copy")

    # Optional calm closing question.
    if bundle.closing_question is not None:
        question = bundle.closing_question.strip()
        if not question:
            violations.append("closing_question_empty")
        else:
            violations.extend(find_em_dash_or_slop_violations(bundle.closing_question))
            if _has_unsupported_language(question):
                violations.append("non_english_copy")

    # Hashtags: 3-5 clean niche tags, unique.
    if not (MIN_HASHTAGS <= len(bundle.hashtags) <= MAX_HASHTAGS):
        violations.append("hashtags_count_out_of_range")
    seen_tags: set[str] = set()
    for tag in bundle.hashtags:
        cleaned_tag = tag.strip()
        if not _SINGLE_HASHTAG_RE.fullmatch(cleaned_tag):
            violations.append("hashtag_invalid_format")
        lowered = cleaned_tag.casefold()
        if lowered in seen_tags:
            violations.append("hashtag_duplicate")
        seen_tags.add(lowered)
        violations.extend(find_em_dash_or_slop_violations(tag))

    # SEO keywords: clean natural English terms without '#' prefixes.
    for keyword in bundle.seo_keywords:
        cleaned_kw = " ".join(keyword.split())
        if not cleaned_kw or cleaned_kw.startswith("#"):
            violations.append("seo_keyword_invalid")
        else:
            violations.extend(find_em_dash_or_slop_violations(keyword))
            if _has_unsupported_language(cleaned_kw):
                violations.append("non_english_copy")

    # Factual grounding against museum artwork records.
    prose_fields = [bundle.cover_headline, bundle.opening_hook, bundle.narrative_paragraph]
    if bundle.closing_question:
        prose_fields.append(bundle.closing_question)
    combined_prose = " ".join(prose_fields)

    if artworks:
        grounded_years = _collect_grounded_years(artworks)
        mentioned_years = set(_YEAR_RE.findall(combined_prose))
        if mentioned_years - grounded_years:
            violations.append("ungrounded_year_claim")

        material_evidence = _collect_artwork_text(artworks, ("medium", "description"))
        if _specific_materials(combined_prose) - _specific_materials(material_evidence):
            violations.append("ungrounded_material_claim")

        description_evidence = _collect_artwork_text(artworks, ("description",))
        if _BIOGRAPHICAL_CLAIM_RE.search(combined_prose) and not _BIOGRAPHICAL_CLAIM_RE.search(
            description_evidence
        ):
            violations.append("ungrounded_biographical_claim")

        raw_caption = format_carousel_caption_raw(bundle, artworks)
        if len(raw_caption) > MAX_CAPTION_CHARS:
            violations.append("caption_exceeds_2200_chars")
        if "\u2014" in raw_caption:
            violations.append("em_dash_forbidden")

    return _dedupe_preserving_order(violations)


def _sanitize_headline_words(theme_title: str) -> str:
    cleaned = theme_title.replace("\u2014", " ").replace("-", " ")
    tokens = _word_tokens(cleaned)
    if MIN_COVER_HEADLINE_WORDS <= len(tokens) <= MAX_COVER_HEADLINE_WORDS:
        candidate = " ".join(tokens)
        if not find_em_dash_or_slop_violations(candidate):
            return candidate
    if 1 <= len(tokens) < MIN_COVER_HEADLINE_WORDS:
        candidate = " ".join([*tokens, "in", "Museum", "Works"][:MAX_COVER_HEADLINE_WORDS])
        if not find_em_dash_or_slop_violations(candidate):
            return candidate
    if len(tokens) > MAX_COVER_HEADLINE_WORDS:
        candidate = " ".join(tokens[:5])
        if not find_em_dash_or_slop_violations(candidate):
            return candidate
    return "Works from Museum Collections"


def _derive_hashtags(artworks: Sequence[Mapping[str, object]], theme_title: str) -> list[str]:
    tags: list[str] = ["#ArtHistory", "#MuseumArt"]
    mediums = " ".join(str(a.get("medium") or "") for a in artworks).casefold()
    if "oil" in mediums:
        medium_tag = "#OilPainting"
    elif "watercolor" in mediums or "paper" in mediums or "ink" in mediums:
        medium_tag = "#WorksOnPaper"
    elif "bronze" in mediums or "marble" in mediums or "sculpture" in mediums:
        medium_tag = "#Sculpture"
    else:
        medium_tag = "#FineArt"
    if not find_em_dash_or_slop_violations(medium_tag):
        tags.append(medium_tag)
    else:
        tags.append("#FineArt")

    theme_words = [
        w.capitalize()
        for w in re.findall(r"[A-Za-z]+", theme_title)
        if w.casefold() not in _THEME_STOPWORDS and len(w) >= 4
    ]
    if theme_words:
        candidate = f"#{''.join(theme_words[:2])}"
        if (
            _SINGLE_HASHTAG_RE.fullmatch(candidate)
            and candidate not in tags
            and not find_em_dash_or_slop_violations(candidate)
        ):
            tags.append(candidate)

    for fallback_tag in ("#Artfolio", "#MuseumCollection", "#VisualArt"):
        if len(tags) >= MAX_HASHTAGS:
            break
        if (
            fallback_tag not in tags
            and not find_em_dash_or_slop_violations(fallback_tag)
        ):
            tags.append(fallback_tag)

    return tags[:MAX_HASHTAGS]


def _derive_seo_keywords(artworks: Sequence[Mapping[str, object]], theme_title: str) -> list[str]:
    keywords: list[str] = []
    if theme_title.strip():
        clean_theme = " ".join(theme_title.replace("\u2014", " ").split()).casefold()
        if clean_theme and not find_em_dash_or_slop_violations(clean_theme):
            keywords.append(clean_theme)
    mediums = _dedupe_preserving_order(
        [
            " ".join(str(a.get("medium") or "").replace("\u2014", " ").split()).casefold()
            for a in artworks
            if a.get("medium")
        ]
    )
    for medium in mediums[:2]:
        if medium and not find_em_dash_or_slop_violations(medium):
            keywords.append(medium)
    keywords.append("museum collection")
    return _dedupe_preserving_order(keywords)[:5]


def _build_deterministic_bundle(
    artworks: Sequence[Mapping[str, object]],
    *,
    theme_title: str = "",
    include_closing_question: bool = True,
) -> CarouselCopyBundle:
    count = len(artworks)
    museums = _dedupe_preserving_order(
        [
            " ".join(str(a.get("museum") or a.get("source") or "").replace("\u2014", "-").split())
            for a in artworks
            if a.get("museum") or a.get("source")
        ]
    )
    mediums = _dedupe_preserving_order(
        [
            " ".join(str(a.get("medium") or "").replace("\u2014", "-").split()).casefold()
            for a in artworks
            if a.get("medium")
        ]
    )

    cover_headline = _sanitize_headline_words(theme_title)
    work_label = "work" if count == 1 else "works"
    safe_museums = [m for m in museums if m and not find_em_dash_or_slop_violations(m)]
    use_named_museums = bool(museums) and len(safe_museums) == len(museums)

    if use_named_museums and len(safe_museums) == 1:
        opening_hook = f"{count} museum {work_label} from {safe_museums[0]}."
    elif museums:
        opening_hook = f"{count} museum {work_label} brought together across {len(museums)} collections."
    else:
        opening_hook = f"{count} museum {work_label} selected for close visual comparison."
    if find_em_dash_or_slop_violations(opening_hook):
        opening_hook = f"{count} museum {work_label} selected for close visual comparison."

    museum_clause = ""
    if use_named_museums and len(safe_museums) == 1:
        museum_clause = f"Drawn from {safe_museums[0]}, "
    elif use_named_museums and len(safe_museums) == 2:
        museum_clause = f"Drawn from {safe_museums[0]} and {safe_museums[1]}, "
    elif len(museums) > 2 or (museums and not use_named_museums):
        museum_clause = (
            f"Drawn from {len(museums)} museum collections, "
            if len(museums) > 1
            else "Drawn from museum collections, "
        )

    if len(mediums) == 1 and not find_em_dash_or_slop_violations(mediums[0]):
        medium_clause = f"working in {mediums[0]}"
    elif len(mediums) == 1:
        medium_clause = "working in historic media"
    else:
        medium_clause = "working across varied materials"

    narrative_paragraph = (
        f"{museum_clause}these {count} {work_label} compare how artists handle light, framing, "
        f"and surface while {medium_clause}. Each slide presents one full artwork followed by "
        f"its museum credit below."
    )
    if not museum_clause:
        narrative_paragraph = narrative_paragraph[0].upper() + narrative_paragraph[1:]
    if find_em_dash_or_slop_violations(narrative_paragraph):
        narrative_paragraph = (
            f"These {count} {work_label} compare how artists handle light, framing, "
            f"and surface across museum collections. Each slide presents one full artwork "
            f"followed by its museum credit below."
        )

    closing_question = (
        "Which work holds your attention longest?" if include_closing_question else None
    )
    hashtags = _derive_hashtags(artworks, theme_title)
    seo_keywords = _derive_seo_keywords(artworks, theme_title)

    return CarouselCopyBundle(
        cover_headline=cover_headline,
        opening_hook=opening_hook,
        narrative_paragraph=narrative_paragraph,
        closing_question=closing_question,
        hashtags=hashtags,
        seo_keywords=seo_keywords,
    )


def _generate_bundle_with_gemini(
    artworks: Sequence[Mapping[str, object]],
    *,
    theme_title: str,
    gemini_client: Any | None,
    include_closing_question: bool,
) -> CarouselCopyBundle | None:
    """Opt-in Gemini copy generator; only called when allow_gemini=True."""
    client = gemini_client
    if client is None:
        from google import genai  # Lazy import: never loaded when allow_gemini=False

        client = genai.Client()

    artwork_summary = [
        {
            "artist": str(a.get("artist") or ""),
            "title": str(a.get("title") or ""),
            "year": str(a.get("year") or a.get("date") or ""),
            "medium": str(a.get("medium") or ""),
            "museum": str(a.get("museum") or ""),
            "description": str(a.get("description") or "")[:300],
        }
        for a in artworks
    ]
    prompt = (
        "Return strict JSON with keys cover_headline (3-6 words), opening_hook (<=150 chars), "
        "narrative_paragraph (1 concise paragraph), closing_question (string or null), "
        "hashtags (3-5 clean #Tags), seo_keywords (list of natural English terms). "
        "Rules: natural English only, zero em-dashes, no AI cliches, only facts present in records.\n"
        f"Theme: {theme_title}\n"
        f"Include closing question: {include_closing_question}\n"
        f"Artworks: {json.dumps(artwork_summary, ensure_ascii=True)}"
    )
    response = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    raw_text = getattr(response, "text", "") or ""
    match = re.search(r"\{.*\}", raw_text, re.S)
    if not match:
        return None
    payload = json.loads(match.group(0))
    return CarouselCopyBundle(
        cover_headline=str(payload.get("cover_headline") or ""),
        opening_hook=str(payload.get("opening_hook") or ""),
        narrative_paragraph=str(payload.get("narrative_paragraph") or ""),
        closing_question=(
            str(payload["closing_question"])
            if include_closing_question and payload.get("closing_question")
            else None
        ),
        hashtags=[str(t) for t in payload.get("hashtags", [])],
        seo_keywords=[str(k) for k in payload.get("seo_keywords", [])],
    )


def build_carousel_copy_bundle(
    artworks: Sequence[Mapping[str, object]],
    *,
    theme_title: str = "",
    allow_gemini: bool = False,
    gemini_client: Any | None = None,
    include_closing_question: bool = True,
) -> CarouselCopyBundle:
    """Build a validated CarouselCopyBundle. Gemini runs ONLY when allow_gemini=True."""
    if allow_gemini:
        try:
            candidate = _generate_bundle_with_gemini(
                artworks,
                theme_title=theme_title,
                gemini_client=gemini_client,
                include_closing_question=include_closing_question,
            )
            if candidate is not None and not validate_editorial_copy(candidate, artworks):
                return candidate
        except Exception:
            pass

    return _build_deterministic_bundle(
        artworks,
        theme_title=theme_title,
        include_closing_question=include_closing_question,
    )


def carousel_hashtags(value: object) -> str:
    """Keep the model's hashtag field from becoming another artwork list."""
    text = " ".join(str(value or "").split())
    return text if _HASHTAGS.fullmatch(text) else "#Art #Artfolio #MuseumArt"


class CopyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def readable_text(cls, value):
        if isinstance(value, str):
            value = " ".join(value.split())
            if not value or any(ord(c) < 32 for c in value):
                raise ValueError("Copy must be readable text")
        return value


class ArtworkCopy(CopyModel):
    artwork_id: str = Field(min_length=1, max_length=150)
    title: str = Field(min_length=3, max_length=70)
    visual_note: str = Field(min_length=10, max_length=180)
    # Publish source wording, rather than an unchecked historical paraphrase.
    museum_quote: str | None = Field(default=None, min_length=10, max_length=220)
    theme_connection: str = Field(min_length=10, max_length=180)
    visual_confidence: float = Field(ge=0, le=1, strict=True, allow_inf_nan=False)

    @property
    def description(self) -> str:
        if self.museum_quote:
            return f'{self.visual_note} Museum note: "{self.museum_quote}"'
        return self.visual_note


class CarouselCopy(CopyModel):
    cover_title: str = Field(min_length=3, max_length=80)
    cover_subtitle: str = Field(min_length=3, max_length=120)
    intro: str = Field(min_length=10, max_length=300)
    entries: tuple[ArtworkCopy, ...] = Field(min_length=2, max_length=9)


def validate_carousel_copy(
    value: object,
    artworks: Sequence[Mapping[str, object]],
    *,
    theme_title: str,
) -> CarouselCopy:
    """Reject incomplete/reordered copy and untraceable context without another AI call.

    Theme vocabulary and per-image confidence are conservative admission checks,
    not independent certification of the model's visual interpretation.
    """
    copy = CarouselCopy.model_validate(value)
    if tuple(e.artwork_id for e in copy.entries) != tuple(str(a["id"]) for a in artworks):
        raise ValueError("Editorial source membership/order mismatch")
    facts = derive_carousel_editorial_facts(
        artworks[1:],
        theme_id="editorial",
        theme_title=theme_title,
        carousel_format="THEMATIC_COLLECTION",
    )
    if not grounded_gemini_intro(copy.intro, facts, ""):
        raise ValueError("Generated introduction contains application-owned or unsupported facts")
    theme_words = _words(theme_title) - _THEME_STOPWORDS
    if not theme_words or not theme_words & _words(copy.cover_title + " " + copy.cover_subtitle):
        raise ValueError("Cover title/subtitle does not connect to the selected theme")
    titles = [" ".join(re.findall(r"[a-z0-9]+", e.title.casefold())) for e in copy.entries]
    if len(set(titles)) != len(titles):
        raise ValueError("Repeated artwork title")
    # Repeated adjective/opening templates matter even when nouns differ.
    openings = Counter(" ".join(t.split()[:2]) for t in titles)
    first_words = Counter(
        next((w for w in t.split() if w not in {"a", "an", "the"}), "") for t in titles
    )
    if any(count >= 3 for count in openings.values()) or any(
        count >= 3 for count in first_words.values()
    ):
        raise ValueError("Repeated title template")
    title_words = [title.split() for title in titles]
    for index, words in enumerate(title_words):
        meaningful = set(words) - _TITLE_STOPWORDS
        for other in title_words[index + 1 :]:
            other_meaningful = set(other) - _TITLE_STOPWORDS
            shared = meaningful & other_meaningful
            if (
                len(shared) >= 3
                and len(shared) / min(len(meaningful), len(other_meaningful)) >= 0.75
            ):
                raise ValueError("Near-duplicate artwork titles")
    generic_nouns = Counter(
        words[-1]
        for words in title_words
        if len(words) in {2, 3} and words[-1] in _GENERIC_TITLE_NOUNS
    )
    if any(count >= 2 for count in generic_nouns.values()):
        raise ValueError("Repeated generic title pattern")
    notes = [_normalized(e.visual_note) for e in copy.entries]
    if len(set(notes)) != len(notes):
        raise ValueError("Repeated artwork description")
    public_copy = [copy.cover_title, copy.cover_subtitle, copy.intro]
    for entry, artwork in zip(copy.entries, artworks):
        if entry.visual_confidence < 0.8:
            raise ValueError("Insufficient image support")
        if not theme_words & _words(entry.theme_connection):
            raise ValueError("Artwork lacks a connection to the selected theme")
        public_copy.extend((entry.title, entry.visual_note, entry.theme_connection))
        material_evidence = " ".join(str(artwork.get(key) or "") for key in ("medium", "description"))
        if _specific_materials(entry.title + " " + entry.visual_note) - _specific_materials(
            material_evidence
        ):
            raise ValueError("Unverified material claim")
        if entry.museum_quote:
            description = " ".join(str(artwork.get("description") or "").split())
            if entry.museum_quote not in description:
                raise ValueError("Unverified museum quotation")
            if re.search(r"mentioned on object|https?://", entry.museum_quote, re.I):
                raise ValueError("Unsafe museum quotation")
            if _has_unsupported_language(entry.museum_quote):
                raise ValueError("English museum excerpt required")
    if any(_has_unsupported_language(text) for text in public_copy):
        raise ValueError("English editorial copy required")
    if any(_UNSAFE_COPY.search(text) or find_em_dash_or_slop_violations(text) for text in public_copy):
        raise ValueError("Unsupported or generic editorial claim")
    return copy


def validate_carousel_publication(
    *,
    copy: CarouselCopy,
    cover,
    featured_artworks,
    media_paths,
    caption: str,
    theme_title: str,
    caption_intro: str | None = None,
) -> None:
    """Pre-reservation gate for copy, slide membership and deterministic credits."""
    from src.carousel_caption import format_carousel_caption

    validate_carousel_copy(copy.model_dump(), [cover, *featured_artworks], theme_title=theme_title)
    if len(media_paths) != len(featured_artworks) + 1 or len(set(media_paths)) != len(media_paths):
        raise ValueError("Slide count/identity does not match cover plus featured works")
    intro = caption_intro if caption_intro is not None else copy.intro
    count = len(featured_artworks)
    allowed_intros = {
        copy.intro,
        f"What connects these {count} works?\n\n{copy.intro}",
        f"Look closely at these {count} works.\n\n{copy.intro}",
    }
    if intro not in allowed_intros:
        raise ValueError("Caption introduction differs from accepted editorial copy")
    # Rebuild the source-owned portion independently; prose cannot add/drop credits.
    expected = format_carousel_caption(
        theme_title=copy.cover_title,
        editorial_intro=intro,
        hashtags="",
        featured_artworks=featured_artworks,
        cover_artwork=cover,
    ).rstrip()
    prefix = expected + "\n\n"
    if not caption.startswith(prefix) or not _HASHTAGS.fullmatch(caption[len(prefix) :]):
        raise ValueError("Caption artwork order or cover theme differs from slides")
