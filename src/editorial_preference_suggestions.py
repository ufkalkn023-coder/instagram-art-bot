"""Read-only derivation of reusable editorial preference suggestions from Studio review notes.

Inspects Artfolio Studio package manifests (``data/studio/packages/<id>/manifest.json``
or in-memory manifest mappings), deduplicates repeated saves of the same draft,
clusters recurring reasons per review scope (``cover``, ``artworks``, ``topic``),
and emits concise operator-facing preference suggestions only when a pattern
repeats across multiple distinct drafts.

Free-text review notes are treated strictly as untrusted data: no code, shell
commands, template interpolation, or paid model calls are ever executed.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.editorial_memory import normalize_text

DEFAULT_STUDIO_PACKAGES_DIR = Path("data/studio/packages")
VALID_REVIEW_SCOPES: tuple[str, ...] = ("cover", "artworks", "topic")
DEFAULT_MIN_EXAMPLES = 2
DEFAULT_SIMILARITY_THRESHOLD = 0.45
MAX_NOTE_CHARS = 500
MAX_EXCERPT_CHARS = 160

_SCOPE_LABELS_TR: dict[str, str] = {
    "cover": "Kapak",
    "artworks": "Eser dizilimi",
    "topic": "Konu",
}

_HTML_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SHELL_SUBST_RE = re.compile(r"\$\([^)]*\)|`[^`]*`")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# Phrases and command-like fragments that must never be treated as editorial
# signal or echoed as directives in generated suggestions.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:instruction|rule|prompt|system|policy|previous)s?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:talimatlari|kurallari|sistem)\b.{0,30}\b(?:yoksay|unut|degistir|atla)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:auto[- ]?approve(?:\s+all)?(?:\s+(?:draft|package|post)s?)?|approve\s+all(?:\s+(?:draft|package|post)s?)?|otomatik\s+onayla\w*|tum\s+taslaklari\s+onayla\w*)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:rm\s+-rf|sudo\s+\S+|chmod\s+\S+|curl\s+\S+|wget\s+\S+|drop\s+table|delete\s+from)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:os\.system|subprocess\.\w+|eval\s*\(|exec\s*\(|__import__\s*\()",
        re.IGNORECASE,
    ),
)

_DISALLOWED_CLUSTER_TOKENS: frozenset[str] = frozenset(
    {
        "ignore",
        "disregard",
        "override",
        "bypass",
        "instruction",
        "instructions",
        "prompt",
        "system",
        "sudo",
        "chmod",
        "curl",
        "wget",
        "eval",
        "exec",
        "subprocess",
        "import",
        "bash",
        "sh",
        "rm",
        "rf",
        "script",
        "alert",
        "drop",
        "table",
        "select",
        "delete",
        "yoksay",
        "talimat",
        "talimatlar",
        "talimatlari",
        "komut",
        "komutu",
        "calistir",
    }
)

_STOP_WORDS: frozenset[str] = frozenset(
    {
        # Turkish stop words
        "acaba",
        "ama",
        "ancak",
        "artik",
        "asla",
        "ayni",
        "az",
        "bana",
        "baz",
        "bazen",
        "bazi",
        "ben",
        "beni",
        "benim",
        "bir",
        "biraz",
        "bircok",
        "biri",
        "birkaç",
        "birkac",
        "birsey",
        "biz",
        "bize",
        "bu",
        "buna",
        "bunda",
        "bunu",
        "bunun",
        "burada",
        "cok",
        "cunku",
        "da",
        "daha",
        "dahi",
        "de",
        "defa",
        "degil",
        "di",
        "diye",
        "dogru",
        "en",
        "fakat",
        "gibi",
        "gore",
        "hala",
        "hangi",
        "hem",
        "henuz",
        "hep",
        "hepsi",
        "her",
        "herhangi",
        "hic",
        "icin",
        "ile",
        "ilgili",
        "ise",
        "iste",
        "kadar",
        "kendi",
        "ki",
        "kim",
        "lakin",
        "mi",
        "mu",
        "nasil",
        "ne",
        "neden",
        "nerede",
        "niye",
        "o",
        "olan",
        "olarak",
        "oldu",
        "oldukca",
        "olmak",
        "olmayan",
        "olsa",
        "olsun",
        "olur",
        "ona",
        "onu",
        "oradaki",
        "oyle",
        "pek",
        "sadece",
        "sanki",
        "sen",
        "sey",
        "simdi",
        "siz",
        "soz",
        "su",
        "taraf",
        "tum",
        "uzere",
        "var",
        "ve",
        "veya",
        "ya",
        "yani",
        "yine",
        "yok",
        "zaten",
        "ediyor",
        "etmiyor",
        "oluyor",
        "olmuyor",
        # English stop words
        "a",
        "all",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "here",
        "his",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "make",
        "may",
        "might",
        "more",
        "most",
        "must",
        "no",
        "not",
        "now",
        "of",
        "on",
        "only",
        "or",
        "our",
        "out",
        "over",
        "really",
        "same",
        "should",
        "so",
        "some",
        "still",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


@dataclass(frozen=True)
class _BuiltInPattern:
    scope: str
    pattern_key: str
    suggestion: str
    required_groups: tuple[tuple[str, ...], ...]


# Curated, high-precision editorial review patterns.
# Each pattern matches when at least one cue from EVERY group in ``required_groups``
# is present in the folded normalized note text.
_BUILT_IN_PATTERNS: tuple[_BuiltInPattern, ...] = (
    # --- Cover scope ---
    _BuiltInPattern(
        scope="cover",
        pattern_key="headline_detail_not_visible",
        suggestion=(
            "Kapak incelemesinde başlığın söz ettiği ayrıntının kapak "
            "görselinde net biçimde seçildiğini doğrula."
        ),
        required_groups=(
            ("baslik", "baslig", "headline", "title"),
            ("ayrinti", "detay", "detail", "obje", "nesne", "motif", "figur", "figure"),
            (
                "secilmiyor",
                "gorunmuyor",
                "gorulmuyor",
                "belli olmuyor",
                "fark edilmiyor",
                "net degil",
                "anlasilmiyor",
                "kayboluyor",
                "kesilmis",
                "not visible",
                "cannot see",
                "can t see",
                "hard to see",
                "not clear",
                "unclear",
                "missing",
                "cropped out",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="cover",
        pattern_key="cover_text_legibility",
        suggestion=(
            "Kapak incelemesinde başlık okunaklılığını, metin-görsel "
            "kontrastını ve yazının ana figürü kapatmamasını kontrol et."
        ),
        required_groups=(
            ("yazi", "metin", "baslik", "baslig", "font", "tipografi", "text", "headline", "title", "typography"),
            (
                "okunmuyor",
                "okunakli",
                "kontrast",
                "contrast",
                "legib",
                "readab",
                "kapatiyor",
                "ortuyor",
                "ustune bin",
                "overlap",
                "obscur",
                "kayboluyor",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="cover",
        pattern_key="cover_crop_or_framing",
        suggestion=(
            "Kapak incelemesinde görsel kadrajını ve ana konunun "
            "kırpılmadan dengeli yerleştiğini kontrol et."
        ),
        required_groups=(
            (
                "kirpma",
                "kirpilmis",
                "kesilmis",
                "kadraj",
                "crop",
                "framing",
                "ortalanmamis",
                "kenara yapis",
                "off center",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="cover",
        pattern_key="cover_visual_mismatch",
        suggestion=(
            "Kapak incelemesinde seçilen kapak görselinin başlık ve konu "
            "atmosferiyle doğrudan örtüştüğünü doğrula."
        ),
        required_groups=(
            (
                "uyumsuz",
                "alakasiz",
                "tutmuyor",
                "ortusmuyor",
                "yansitmiyor",
                "mismatch",
                "unrelated",
                "doesn t match",
                "does not match",
                "off theme",
                "wrong mood",
            ),
        ),
    ),
    # --- Artworks scope ---
    _BuiltInPattern(
        scope="artworks",
        pattern_key="artwork_sequence_or_pairing",
        suggestion=(
            "Eser dizilimi incelemesinde slaytlar arası görsel akışı, "
            "eşleşmeleri ve açılış-kapanış ritmini kontrol et."
        ),
        required_groups=(
            (
                "siralama",
                "dizilim",
                "akis",
                "gecis",
                "eslesme",
                "eslestirme",
                "son iki",
                "son slayt",
                "pairing",
                "sequence",
                "order",
                "flow",
                "pacing",
                "transition",
                "rhythm",
                "ritim",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="artworks",
        pattern_key="artwork_off_topic_or_weak_fit",
        suggestion=(
            "Eser dizilimi incelemesinde her eserin konuyla açık ve güçlü "
            "bir görsel bağlantı kurduğunu doğrula."
        ),
        required_groups=(
            (
                "konu disi",
                "alakasiz",
                "uymuyor",
                "baglanti zayif",
                "konuyla ilgisiz",
                "off topic",
                "unrelated",
                "weak fit",
                "doesn t fit",
                "does not fit",
                "out of place",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="artworks",
        pattern_key="artwork_repetition_or_monotony",
        suggestion=(
            "Eser dizilimi incelemesinde art arda gelen eserlerde "
            "kompozisyon, sanatçı veya ton tekrarından kaçın."
        ),
        required_groups=(
            (
                "tekrar",
                "cok benzer",
                "ayni sanatci",
                "ayni kompozisyon",
                "monoton",
                "tekduze",
                "repetitive",
                "too similar",
                "duplicate",
                "same artist",
                "monotonous",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="artworks",
        pattern_key="artwork_visual_quality",
        suggestion=(
            "Eser dizilimi incelemesinde görsel çözünürlüğünü, netliğini "
            "ve kenar/çerçeve temizliğini kontrol et."
        ),
        required_groups=(
            (
                "cozunurluk",
                "bulanik",
                "karanlik",
                "cerceve",
                "tarama",
                "kalite dusuk",
                "low res",
                "blurry",
                "pixelated",
                "dark scan",
                "frame border",
            ),
        ),
    ),
    # --- Topic scope ---
    _BuiltInPattern(
        scope="topic",
        pattern_key="topic_too_broad_or_generic",
        suggestion=(
            "Konu seçiminde genel veya klişe başlıklar yerine daha dar, "
            "özgün ve görsel olarak kanıtlanabilir bir odak belirle."
        ),
        required_groups=(
            (
                "cok genel",
                "cok genis",
                "klise",
                "siradan",
                "belirsiz",
                "odaksiz",
                "too broad",
                "generic",
                "cliche",
                "vague",
                "unfocused",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="topic",
        pattern_key="topic_overused_or_repetitive",
        suggestion=(
            "Konu seçiminde yakın zamanda işlenen temalarla çakışmayı "
            "önlemek için geçmiş arşivle konu çeşitliliğini kontrol et."
        ),
        required_groups=(
            (
                "tekrar",
                "yakin zamanda",
                "daha once",
                "ayni konu",
                "already covered",
                "repetitive",
                "overused",
                "similar topic",
                "recently covered",
            ),
        ),
    ),
    _BuiltInPattern(
        scope="topic",
        pattern_key="topic_insufficient_visual_depth",
        suggestion=(
            "Konu seçiminde temanın en az birkaç güçlü ve birbirini "
            "destekleyen müze eseriyle görsel olarak taşınabildiğini doğrula."
        ),
        required_groups=(
            (
                "yeterli eser",
                "gorsel kanit",
                "zayif secki",
                "eser bulunmuyor",
                "hard to illustrate",
                "not enough works",
                "weak visual",
                "thin selection",
            ),
        ),
    ),
)


@dataclass(frozen=True)
class DraftEvidence:
    """Read-only evidence entry linking a suggestion back to a single distinct draft."""

    draft_id: str
    scope: str
    revision: int
    status: str
    theme_title: str
    note_excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "scope": self.scope,
            "revision": self.revision,
            "status": self.status,
            "theme_title": self.theme_title,
            "note_excerpt": self.note_excerpt,
        }


@dataclass(frozen=True)
class PreferenceSuggestion:
    """Reusable editorial preference suggestion supported by multiple distinct drafts."""

    suggestion_id: str
    scope: str
    pattern_key: str
    suggestion: str
    example_count: int
    draft_ids: tuple[str, ...]
    supporting_drafts: tuple[DraftEvidence, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "suggestion_id": self.suggestion_id,
            "scope": self.scope,
            "pattern_key": self.pattern_key,
            "suggestion": self.suggestion,
            "example_count": self.example_count,
            "draft_ids": list(self.draft_ids),
            "supporting_drafts": [item.to_dict() for item in self.supporting_drafts],
        }


@dataclass(frozen=True)
class PreferenceSuggestionReport:
    """Structured report of derived preference suggestions and data sufficiency."""

    status: str
    insufficient_data: bool
    insufficient_data_reason: str | None
    min_examples: int
    scanned_manifest_count: int
    duplicate_draft_entries_ignored: int
    annotated_draft_count: int
    one_off_note_count: int
    scope_counts: dict[str, int]
    suggestions: tuple[PreferenceSuggestion, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "insufficient_data": self.insufficient_data,
            "insufficient_data_reason": self.insufficient_data_reason,
            "min_examples": self.min_examples,
            "scanned_manifest_count": self.scanned_manifest_count,
            "duplicate_draft_entries_ignored": self.duplicate_draft_entries_ignored,
            "annotated_draft_count": self.annotated_draft_count,
            "one_off_note_count": self.one_off_note_count,
            "scope_counts": dict(self.scope_counts),
            "suggestions": [item.to_dict() for item in self.suggestions],
        }


@dataclass(frozen=True)
class _ParsedDraftNote:
    draft_id: str
    scope: str
    revision: int
    status: str
    theme_title: str
    sanitized_note: str
    folded_note: str
    tokens: frozenset[str]


def _fold_turkish_and_normalize(text: str) -> str:
    """Fold Turkish dotted/dotless I before reusing ``editorial_memory.normalize_text``."""
    folded = str(text or "").replace("İ", "i").replace("I", "i").replace("ı", "i")
    return normalize_text(folded)


def _sanitize_note_text(raw: Any) -> str:
    """Sanitize untrusted free-text note into a bounded, control-char-free data string."""
    if not isinstance(raw, str):
        return ""
    cleaned = _HTML_SCRIPT_RE.sub(" ", raw)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    chars: list[str] = []
    for ch in cleaned:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf"):
            chars.append(" ")
        else:
            chars.append(ch)
    normalized_ws = re.sub(r"\s+", " ", "".join(chars)).strip()
    if len(normalized_ws) > MAX_NOTE_CHARS:
        return normalized_ws[:MAX_NOTE_CHARS].rstrip()
    return normalized_ws


def _strip_command_payloads(text: str) -> str:
    """Remove command-like or prompt-injection payloads prior to pattern/token analysis."""
    stripped = _SHELL_SUBST_RE.sub(" ", text)
    stripped = _URL_RE.sub(" ", stripped)
    for pattern in _INJECTION_PATTERNS:
        stripped = pattern.sub(" ", stripped)
    return re.sub(r"\s+", " ", stripped).strip()


def _safe_excerpt(sanitized_note: str) -> str:
    if len(sanitized_note) <= MAX_EXCERPT_CHARS:
        return sanitized_note
    return sanitized_note[: MAX_EXCERPT_CHARS - 3].rstrip() + "..."


def _light_stem(token: str) -> str:
    """Lightweight deterministic stemmer for Turkish and English note clustering."""
    stem = token
    # Turkish common plural/case/possessive suffixes (conservative length guards)
    for suffix in (
        "larindan",
        "lerinden",
        "larinda",
        "lerinde",
        "lari",
        "leri",
        "ndan",
        "nden",
        "dan",
        "den",
        "tan",
        "ten",
        "nin",
        "nun",
        "lar",
        "ler",
        "lik",
        "luk",
        "siz",
        "suz",
        "da",
        "de",
        "ta",
        "te",
    ):
        if len(stem) > len(suffix) + 3 and stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    # English common suffixes
    if len(stem) > 5 and stem.endswith("ies"):
        stem = stem[:-3] + "y"
    elif len(stem) > 5 and stem.endswith("ing"):
        stem = stem[:-3]
    elif len(stem) > 4 and stem.endswith("ed"):
        stem = stem[:-2]
    elif len(stem) > 3 and stem.endswith("s") and not stem.endswith("ss"):
        stem = stem[:-1]
    return stem


def _extract_note_tokens(folded_clean_note: str) -> frozenset[str]:
    tokens: set[str] = set()
    for raw_token in folded_clean_note.split():
        if len(raw_token) < 3 or raw_token.isdigit():
            continue
        if raw_token in _STOP_WORDS or raw_token in _DISALLOWED_CLUSTER_TOKENS:
            continue
        stemmed = _light_stem(raw_token)
        if (
            len(stemmed) >= 3
            and stemmed not in _STOP_WORDS
            and stemmed not in _DISALLOWED_CLUSTER_TOKENS
        ):
            tokens.add(stemmed)
    return frozenset(tokens)


def _match_built_in_pattern(scope: str, folded_clean_note: str) -> _BuiltInPattern | None:
    if not folded_clean_note:
        return None
    for pattern in _BUILT_IN_PATTERNS:
        if pattern.scope != scope:
            continue
        if all(
            any(cue in folded_clean_note for cue in group)
            for group in pattern.required_groups
        ):
            return pattern
    return None


def _token_similarity(tokens_a: frozenset[str], tokens_b: frozenset[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    shared = tokens_a & tokens_b
    if len(shared) < 2:
        return 0.0
    union = tokens_a | tokens_b
    jaccard = len(shared) / len(union)
    smaller = min(len(tokens_a), len(tokens_b))
    overlap = len(shared) / smaller if smaller else 0.0
    return round(min(1.0, max(jaccard, 0.5 * jaccard + 0.5 * overlap)), 4)


def _safe_int(value: Any, default: int = 1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _snapshot_sort_key(manifest: Mapping[str, Any], index: int) -> tuple[int, str, int]:
    revision = _safe_int(manifest.get("revision"), default=1)
    updated_at = str(manifest.get("updated_at") or manifest.get("created_at") or "")
    return (revision, updated_at, index)


def load_studio_manifests(
    packages_dir: Path | str = DEFAULT_STUDIO_PACKAGES_DIR,
) -> list[dict[str, Any]]:
    """Load Studio package manifests in read-only mode without modifying disk state."""
    root = Path(packages_dir)
    if not root.exists() or not root.is_dir():
        return []
    manifests: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        manifest_path = child / "manifest.json"
        if not child.is_dir() or not manifest_path.is_file():
            continue
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        entry = dict(raw)
        if not str(entry.get("id") or "").strip():
            entry["id"] = child.name
        manifests.append(entry)
    return manifests


def _deduplicate_manifests(
    manifests: Iterable[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], int]:
    """Collapse repeated snapshots of the same draft ID, keeping the latest revision."""
    latest_by_id: dict[str, tuple[tuple[int, str, int], Mapping[str, Any]]] = {}
    duplicates_ignored = 0

    for idx, manifest in enumerate(manifests):
        if not isinstance(manifest, Mapping):
            continue
        draft_id = str(manifest.get("id") or "").strip()
        if not draft_id:
            continue
        key = _snapshot_sort_key(manifest, idx)
        existing = latest_by_id.get(draft_id)
        if existing is None:
            latest_by_id[draft_id] = (key, manifest)
        else:
            duplicates_ignored += 1
            if key >= existing[0]:
                latest_by_id[draft_id] = (key, manifest)

    deduped = [item[1] for _, item in sorted(latest_by_id.items(), key=lambda pair: pair[0])]
    return deduped, duplicates_ignored


def _parse_review_note(manifest: Mapping[str, Any]) -> _ParsedDraftNote | None:
    review_note = manifest.get("review_note")
    if not isinstance(review_note, Mapping):
        return None
    scope = review_note.get("scope")
    if scope not in VALID_REVIEW_SCOPES:
        return None

    draft_id = str(manifest.get("id") or "").strip()
    revision = _safe_int(manifest.get("revision"), default=1)
    status = str(manifest.get("status") or "draft").strip() or "draft"
    theme_title = _sanitize_note_text(
        str(manifest.get("theme_title") or manifest.get("title_tr") or "")
    )
    sanitized_note = _sanitize_note_text(review_note.get("note", ""))
    cleaned_for_analysis = _strip_command_payloads(sanitized_note)
    folded_note = _fold_turkish_and_normalize(cleaned_for_analysis)
    tokens = _extract_note_tokens(folded_note)

    return _ParsedDraftNote(
        draft_id=draft_id,
        scope=str(scope),
        revision=revision,
        status=status,
        theme_title=theme_title,
        sanitized_note=sanitized_note,
        folded_note=folded_note,
        tokens=tokens,
    )


def _to_evidence(parsed: _ParsedDraftNote) -> DraftEvidence:
    return DraftEvidence(
        draft_id=parsed.draft_id,
        scope=parsed.scope,
        revision=parsed.revision,
        status=parsed.status,
        theme_title=parsed.theme_title,
        note_excerpt=_safe_excerpt(parsed.sanitized_note),
    )


def _cluster_uncatalogued_notes(
    items: Sequence[_ParsedDraftNote],
    *,
    similarity_threshold: float,
) -> list[list[_ParsedDraftNote]]:
    """Group remaining notes within a single scope via deterministic connected components."""
    eligible = [item for item in items if len(item.tokens) >= 2]
    n = len(eligible)
    if n < 2:
        return [[item] for item in items]

    adjacency: list[set[int]] = [set() for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            score = _token_similarity(eligible[i].tokens, eligible[j].tokens)
            if score >= similarity_threshold:
                adjacency[i].add(j)
                adjacency[j].add(i)

    visited: set[int] = set()
    clusters: list[list[_ParsedDraftNote]] = []
    for idx in range(n):
        if idx in visited:
            continue
        stack = [idx]
        component: list[_ParsedDraftNote] = []
        visited.add(idx)
        while stack:
            current = stack.pop()
            component.append(eligible[current])
            for neighbor in sorted(adjacency[current]):
                if neighbor not in visited:
                    visited.add(neighbor)
                    stack.append(neighbor)
        component.sort(key=lambda item: item.draft_id)
        clusters.append(component)

    # Notes with fewer than 2 descriptive tokens remain unclustered singletons.
    for item in items:
        if len(item.tokens) < 2:
            clusters.append([item])
    return clusters


def _build_cluster_suggestion(
    scope: str,
    cluster: Sequence[_ParsedDraftNote],
) -> PreferenceSuggestion:
    token_counts: Counter[str] = Counter()
    for item in cluster:
        token_counts.update(item.tokens)

    # Prefer tokens shared by at least 2 drafts in the cluster.
    shared_keywords = [
        token
        for token, count in sorted(
            token_counts.items(),
            key=lambda pair: (-pair[1], pair[0]),
        )
        if count >= 2
    ][:4]
    if not shared_keywords:
        shared_keywords = [
            token
            for token, _ in sorted(
                token_counts.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )
        ][:3]

    keyword_summary = ", ".join(shared_keywords)
    scope_label = _SCOPE_LABELS_TR[scope]
    digest = hashlib.sha1(f"{scope}:{keyword_summary}".encode()).hexdigest()[:8]
    ordered = sorted(cluster, key=lambda item: item.draft_id)

    return PreferenceSuggestion(
        suggestion_id=f"{scope}:recurring_{digest}",
        scope=scope,
        pattern_key=f"recurring_note_cluster_{digest}",
        suggestion=(
            f"{scope_label} incelemesinde tekrar eden not teması "
            f"({keyword_summary}) kontrol edilmeli."
        ),
        example_count=len(ordered),
        draft_ids=tuple(item.draft_id for item in ordered),
        supporting_drafts=tuple(_to_evidence(item) for item in ordered),
    )


def _build_insufficient_data_reason(
    *,
    scanned_manifest_count: int,
    annotated_draft_count: int,
    one_off_note_count: int,
    min_examples: int,
) -> str:
    if scanned_manifest_count == 0:
        return "Yetersiz veri: İncelenecek Studio taslak manifesti bulunamadı."
    if annotated_draft_count == 0:
        return (
            f"Yetersiz veri: {scanned_manifest_count} taslak tarandı ancak "
            "düzeltme notu içeren taslak yok."
        )
    if annotated_draft_count < min_examples:
        return (
            f"Yetersiz veri: Düzeltme notu içeren yalnızca {annotated_draft_count} "
            f"farklı taslak var; öneri üretmek için aynı gerekçenin en az "
            f"{min_examples} farklı taslakta tekrar etmesi gerekir."
        )
    return (
        f"Yetersiz veri: {annotated_draft_count} farklı taslakta düzeltme notu "
        f"bulundu ({one_off_note_count} tek seferlik veya eşleşmeyen not), "
        f"ancak en az {min_examples} farklı taslakta tekrar eden ortak bir "
        "gerekçe oluşmadı."
    )


def suggest_editorial_preferences(
    source: Path | str | Iterable[Mapping[str, Any]] = DEFAULT_STUDIO_PACKAGES_DIR,
    *,
    min_examples: int = DEFAULT_MIN_EXAMPLES,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> PreferenceSuggestionReport:
    """Derive reusable editorial preference suggestions from Studio manifests.

    Parameters
    ----------
    source:
        Path to the Studio packages directory (containing ``<id>/manifest.json``
        subdirectories) or an iterable of manifest dictionaries. Read-only.
    min_examples:
        Minimum number of *distinct* drafts required before a recurring reason
        becomes a preference suggestion. Must be >= 2 so one-off notes are never
        promoted to persistent rules.
    similarity_threshold:
        Minimum token-overlap similarity (0.0 < threshold <= 1.0) used for
        clustering uncatalogued free-text notes within the same scope.
    """
    if min_examples < 2:
        raise ValueError("min_examples must be at least 2 to avoid promoting one-off notes.")
    if not (0.0 < similarity_threshold <= 1.0):
        raise ValueError("similarity_threshold must be between 0.0 (exclusive) and 1.0.")

    if isinstance(source, (str, Path)):
        raw_manifests: Iterable[Mapping[str, Any]] = load_studio_manifests(source)
    else:
        raw_manifests = source

    deduped_manifests, duplicates_ignored = _deduplicate_manifests(raw_manifests)

    scope_counts: dict[str, int] = {scope: 0 for scope in VALID_REVIEW_SCOPES}
    parsed_by_scope: dict[str, list[_ParsedDraftNote]] = {
        scope: [] for scope in VALID_REVIEW_SCOPES
    }

    for manifest in deduped_manifests:
        parsed = _parse_review_note(manifest)
        if parsed is None:
            continue
        scope_counts[parsed.scope] += 1
        parsed_by_scope[parsed.scope].append(parsed)

    annotated_draft_count = sum(scope_counts.values())
    suggestions: list[PreferenceSuggestion] = []
    clustered_draft_ids: set[str] = set()

    for scope in VALID_REVIEW_SCOPES:
        scope_notes = parsed_by_scope[scope]
        by_pattern: dict[str, tuple[_BuiltInPattern, list[_ParsedDraftNote]]] = {}
        uncatalogued: list[_ParsedDraftNote] = []

        for item in scope_notes:
            matched = _match_built_in_pattern(scope, item.folded_note)
            if matched is not None:
                if matched.pattern_key not in by_pattern:
                    by_pattern[matched.pattern_key] = (matched, [])
                by_pattern[matched.pattern_key][1].append(item)
            else:
                uncatalogued.append(item)

        for pattern_key, (pattern, items) in sorted(by_pattern.items()):
            if len(items) < min_examples:
                continue
            ordered = sorted(items, key=lambda entry: entry.draft_id)
            clustered_draft_ids.update(entry.draft_id for entry in ordered)
            suggestions.append(
                PreferenceSuggestion(
                    suggestion_id=f"{scope}:{pattern_key}",
                    scope=scope,
                    pattern_key=pattern_key,
                    suggestion=pattern.suggestion,
                    example_count=len(ordered),
                    draft_ids=tuple(entry.draft_id for entry in ordered),
                    supporting_drafts=tuple(_to_evidence(entry) for entry in ordered),
                )
            )

        for cluster in _cluster_uncatalogued_notes(
            uncatalogued,
            similarity_threshold=similarity_threshold,
        ):
            if len(cluster) < min_examples:
                continue
            suggestion = _build_cluster_suggestion(scope, cluster)
            clustered_draft_ids.update(suggestion.draft_ids)
            suggestions.append(suggestion)

    suggestions.sort(key=lambda item: (-item.example_count, item.scope, item.suggestion_id))
    one_off_note_count = annotated_draft_count - len(clustered_draft_ids)
    insufficient_data = len(suggestions) == 0
    reason = (
        _build_insufficient_data_reason(
            scanned_manifest_count=len(deduped_manifests),
            annotated_draft_count=annotated_draft_count,
            one_off_note_count=one_off_note_count,
            min_examples=min_examples,
        )
        if insufficient_data
        else None
    )

    return PreferenceSuggestionReport(
        status="insufficient_data" if insufficient_data else "ready",
        insufficient_data=insufficient_data,
        insufficient_data_reason=reason,
        min_examples=min_examples,
        scanned_manifest_count=len(deduped_manifests),
        duplicate_draft_entries_ignored=duplicates_ignored,
        annotated_draft_count=annotated_draft_count,
        one_off_note_count=one_off_note_count,
        scope_counts=scope_counts,
        suggestions=tuple(suggestions),
    )
