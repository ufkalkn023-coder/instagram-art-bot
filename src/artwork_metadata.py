"""Deterministic normalization for artwork identities and coarse metadata."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum


class ArtworkDateCertainty(str, Enum):
    EXACT = "exact"
    APPROXIMATE = "approximate"
    RANGE = "range"
    CENTURY = "century"


@dataclass(frozen=True)
class ArtworkDateInfo:
    earliest_year: int
    latest_year: int
    representative_year: int
    certainty: ArtworkDateCertainty
    earliest_approximate: bool = False
    latest_approximate: bool = False


def _plain_identity(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = unicodedata.normalize("NFKC", value).casefold().strip()
    if not normalized:
        return None
    characters = [
        character if character.isalnum() or unicodedata.category(character).startswith("M") else " "
        for character in normalized
    ]
    result = " ".join("".join(characters).split())
    return result or None


def normalize_artist_identity(value: object) -> str | None:
    """Normalize an explicit artist name without fuzzy or inferred matching."""
    if not isinstance(value, str):
        return None
    normalized = unicodedata.normalize("NFKC", value).strip()
    initial_result = _plain_identity(normalized)
    if initial_result in {
        "unknown",
        "unknown artist",
        "artist unknown",
        "unknown maker",
        "maker unknown",
        "unidentified artist",
        "unidentified maker",
        "anonymous",
        "anonymous artist",
        "artist anonymous",
    }:
        return None
    if normalized.count(",") == 1:
        surname, given = normalized.split(",", 1)
        if surname.strip() and given.strip():
            normalized = f"{given.strip()} {surname.strip()}"
    result = _plain_identity(normalized)
    return result


def normalize_museum_identity(value: object) -> str | None:
    """Normalize explicit museum metadata; aliases remain registry-controlled."""
    result = _plain_identity(value)
    if result in {"unknown", "unknown museum", "museum unknown"}:
        return None
    return result


def identity_keys(
    canonical_name: str | None,
    aliases: tuple[str, ...],
    *,
    museum: bool = False,
) -> frozenset[str]:
    normalize = normalize_museum_identity if museum else normalize_artist_identity
    return frozenset(
        key for value in (canonical_name, *aliases) if (key := normalize(value)) is not None
    )


def parse_artwork_date(value: object) -> ArtworkDateInfo | None:
    """Parse only common, unambiguous CE date forms and preserve their uncertainty."""
    raw = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    if not raw:
        return None
    raw = raw.replace("–", "-").replace("—", "-")

    century = re.fullmatch(r"(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\s+century", raw)
    if century:
        number = int(century.group(1))
        if 6 <= number <= 21:
            earliest = (number - 1) * 100
            latest = earliest + 99
            return ArtworkDateInfo(
                earliest,
                latest,
                (earliest + latest) // 2,
                ArtworkDateCertainty.CENTURY,
            )

    date_range = re.fullmatch(
        r"(?:(c|ca|circa)\.?\s*)?(\d{3,4})\s*-\s*(\d{3,4})",
        raw,
    )
    if date_range:
        approximate = date_range.group(1) is not None
        earliest, latest = (int(date_range.group(2)), int(date_range.group(3)))
        if 500 <= earliest <= latest <= 2100:
            return ArtworkDateInfo(
                earliest,
                latest,
                (earliest + latest) // 2,
                ArtworkDateCertainty.RANGE,
                earliest_approximate=approximate,
                latest_approximate=approximate,
            )

    abbreviated_range = re.fullmatch(r"(\d{4})\s*-\s*(\d{2})", raw)
    if abbreviated_range:
        earliest = int(abbreviated_range.group(1))
        latest = (earliest // 100) * 100 + int(abbreviated_range.group(2))
        if 500 <= earliest <= latest <= 2100:
            return ArtworkDateInfo(
                earliest,
                latest,
                (earliest + latest) // 2,
                ArtworkDateCertainty.RANGE,
            )

    point = re.fullmatch(r"(?:(c|ca|circa)\.?\s*)?(\d{3,4})", raw)
    if point:
        year = int(point.group(2))
        if 500 <= year <= 2100:
            certainty = (
                ArtworkDateCertainty.APPROXIMATE
                if point.group(1)
                else ArtworkDateCertainty.EXACT
            )
            approximate = certainty is ArtworkDateCertainty.APPROXIMATE
            return ArtworkDateInfo(
                year,
                year,
                year,
                certainty,
                earliest_approximate=approximate,
                latest_approximate=approximate,
            )
    return None


# Dates museums state without a three- or four-digit year. Eras are written in capitals; "c." is circa.
_BCE_RE = re.compile(r"\b(?:BCE?\b|B\.\s?C\.)")
_WORDED_DATE_RE = re.compile(
    r"(?:st|nd|rd|th)[\s-]+centur(?:y|ies)\b"                                       # late 15th/early 16th century
    r"|(?<!\d)\d{1,2}\s*(?:BCE?\b|CE\b|AD\b|B\.\s?C\.|C\.\s?E\.|A\.\s?D\.)"  # c. 50 BCE, 1-25 CE
    r"|\b(?!un(?:known|certain|dated|identified)\b)\w+\s+(?:period|dynasty)\b"     # Qianlong period
    r"|\b(?:edo|meiji)\b",                                                         # late Edo
    re.IGNORECASE,
)
# "20th century fake": the date of the imitation, not of the work it looks like.
_IMITATION_RE = re.compile(r"\b(?:fake|forgery|imitation|reproduction|copy)\b", re.IGNORECASE)


def states_bce(value: object) -> bool:
    """True when the date names the BCE era, so its numbers are not CE years ("c. 1479\u20131425 BCE")."""
    return bool(_BCE_RE.search(str(value or "")))


def is_worded_date(value: object) -> bool:
    """True for a date stated as a century, an era year or a period; blank, "n.d." and "Unknown" are none."""
    text = str(value or "")
    return bool(_WORDED_DATE_RE.search(text)) and not _IMITATION_RE.search(text)


def period_bucket(value: object) -> str | None:
    info = parse_artwork_date(value)
    if info is None:
        return None
    year = info.representative_year
    if year < 1500:
        return "pre-1500"
    if year < 1600:
        return "1500-1599"
    if year < 1700:
        return "1600-1699"
    if year < 1800:
        return "1700-1799"
    if year < 1850:
        return "1800-1849"
    if year < 1900:
        return "1850-1899"
    if year < 1950:
        return "1900-1949"
    return "1950+"


def normalize_medium_family(medium: object, classification: object = None) -> str | None:
    """Normalize explicit medium metadata into stable, coarse families."""
    value = " ".join((str(medium or ""), str(classification or ""))).casefold()
    if not value.strip():
        return None
    families = (
        ("watercolor", ("watercolor", "watercolour")),
        ("pastel", ("pastel",)),
        ("tempera", ("tempera",)),
        ("photograph", ("photograph", "gelatin silver", "albumen")),
        ("textile", ("textile", "tapestry", "embroidery", "woven")),
        ("print", ("print", "etching", "engraving", "lithograph", "woodcut", "screenprint")),
        ("drawing", ("drawing", "graphite", "pencil", "charcoal", "chalk", "ink on paper")),
        ("oil", ("oil",)),
    )
    for family, markers in families:
        if any(marker in value for marker in markers):
            return family
    return "other"


# Catalogue annotations appended to maker names. They document how the attribution
# was made (signature, inscription) and belong in the raw record, not in a credit line.
_CATALOGUE_NOTE_RE = re.compile(
    r"\s*\((?:signed by artist|mentioned on object|signed|inscribed|monogrammed|dated)\)\s*",
    re.IGNORECASE,
)
_ATTRIBUTION_NOTES: dict[str, str] = {
    "værksted": "Workshop of",
    "vaerksted": "Workshop of",
    "workshop": "Workshop of",
    "workshop of": "Workshop of",
    "attributed to": "Attributed to",
    "circle of": "Circle of",
    "follower of": "Follower of",
    "school of": "School of",
}
_ATTRIBUTION_NOTE_RE = re.compile(r"\s*\((" + "|".join(map(re.escape, _ATTRIBUTION_NOTES)) + r")\)\s*", re.IGNORECASE)

_DUTCH_MEDIUM_TERMS: tuple[tuple[str, str], ...] = (
    (r"\bolieverf\b", "oil"),
    (r"\bop doek\b", "on canvas"),
    (r"\bop paneel\b", "on panel"),
    (r"\bop papier\b", "on paper"),
    (r"\bop karton\b", "on cardboard"),
    (r"\bop koper\b", "on copper"),
    (r"\bop blik\b", "on tin"),
    (r"\bop hout\b", "on wood"),
    (r"\bop\b", "on"),
    (r"\bopgeplakt\b", "mounted"),
    (r"\bdoek\b", "canvas"),
    (r"\bpaneel\b", "panel"),
    (r"\bpapier\b", "paper"),
    (r"\bkarton\b", "cardboard"),
    (r"\bkoper\b", "copper"),
    (r"\bhout\b", "wood"),
    (r"\bemail\b", "enamel"),
    (r"\blak\b", "lacquer"),
)
_DUTCH_STRETCHER_RE = re.compile(r",?\s*opgespannen op spieraam", re.IGNORECASE)


def display_artist_name(value: object) -> str:
    """Viewer-facing maker credit with catalogue notes removed. Raw records are untouched.

    "Jan Both (mentioned on object)" -> "Jan Both";
    "Rembrandt van Rijn (værksted)" -> "Workshop of Rembrandt van Rijn";
    "Willem van de Velde (II)" keeps its generational marker;
    "Monogrammist JDC(?)" keeps its uncertainty mark (owner decision K1, 2026-12-09).
    """
    text = " ".join(str(value or "").replace("—", "-").split())
    if not text:
        return ""
    text = _CATALOGUE_NOTE_RE.sub(" ", text).strip()
    # Städel attribution notes are German: "Monogrammist AVD oder ADV; möglicherweise Ary de Vois (?)".
    # The museum's "(?)" stays verbatim (owner decision K1, 2026-12-09; overrides Phase 10).
    text = re.sub(r"\s*;\s*möglicherweise\s+", ", possibly ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bmöglicherweise\b", "possibly", text, flags=re.IGNORECASE)
    text = re.sub(r"\boder\b", "or", text)
    text = text.strip()
    match = _ATTRIBUTION_NOTE_RE.search(text)
    if match:
        prefix = _ATTRIBUTION_NOTES[match.group(1).lower()]
        text = f"{prefix} {_ATTRIBUTION_NOTE_RE.sub(' ', text).strip()}"
    return " ".join(text.split())


def display_medium(value: object) -> str:
    """Viewer-facing English medium for common Dutch Rijksmuseum medium strings."""
    text = " ".join(str(value or "").replace("—", "-").split())
    if not text or not re.search(r"\b(?:olieverf|doek|paneel|karton|spieraam|opgeplakt|koper|blik)\b", text, re.IGNORECASE):
        return text
    text = _DUTCH_STRETCHER_RE.sub("", text)
    for pattern, replacement in _DUTCH_MEDIUM_TERMS:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    text = " ".join(text.split())
    return text[:1].upper() + text[1:]


PLAQUE_TITLE_MAX_CHARS = 90
_SERIES_TAIL_RE = re.compile(r"(?:,?\s*(?:-\s*)?No\.\s*\d+)?,?\s+(?:from the series|from the album|also known as)\b.*$", re.IGNORECASE)


_MUSEUM_DASH_RE = re.compile(r"\s*\u2014+\s*")


def display_museum_text(raw: object) -> str:
    """Viewer form of a museum title: every em-dash becomes ", " (owner decision K7, 2026-12-09).

    Applied at display time only (plaques, credit lines); the raw record is unchanged and the
    museum's "(?)" uncertainty mark stays.
    """
    text = _MUSEUM_DASH_RE.sub(", ", " ".join(str(raw or "").split()))
    text = re.sub(r"(?:,\s*){2,}", ", ", text)
    return text.strip(" ,")


def display_title(raw: object) -> str:
    """Viewer title: the full museum title when it is short, else its core.

    "Mitsuke: Ferries Crossing the Tenryu River (Mitsuke, Tenryugawa funawatashi), from the
    series ..." -> "Mitsuke: Ferries Crossing the Tenryu River". Used by the slide plaque and
    the caption credits (Instagram's 2,200 character limit); the raw record keeps the full title.
    """
    title = display_museum_text(raw)
    if len(title) <= PLAQUE_TITLE_MAX_CHARS:
        return title
    known = re.search(r"\bknown as [\u2018'\"\u201c](.+?)[\u2019'\"\u201d]", title)
    if known:
        return known.group(1).strip()
    short = _SERIES_TAIL_RE.sub("", title)
    short = re.sub(r"\s*\([^()]*\)", "", short)
    short = " ".join(short.split()).rstrip(" ,;:-")
    if len(short) <= PLAQUE_TITLE_MAX_CHARS and short:
        return short
    cut = short[: PLAQUE_TITLE_MAX_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}\u2026"
