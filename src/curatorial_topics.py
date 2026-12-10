"""Extensible editorial families, 100-point topic scoring, generic title guard, and topic discovery."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.editorial_memory import EditorialMemory, check_repetition, normalize_text
from src.museum_pool import normalize_artist_name

DEFAULT_TOPIC_POOL_PATH = Path("data/curatorial_topic_pool.json")

# Carousel Formats A..H
FORMAT_A = "visual_collection"
FORMAT_B = "artist_discovery"
FORMAT_C = "chronological_evolution"
FORMAT_D = "comparison"
FORMAT_E = "visual_question"
FORMAT_F = "historical_context"
FORMAT_G = "detail_discovery"
FORMAT_H = "aesthetic_collection"

CAROUSEL_FORMATS: dict[str, str] = {
    "A": FORMAT_A,
    "B": FORMAT_B,
    "C": FORMAT_C,
    "D": FORMAT_D,
    "E": FORMAT_E,
    "F": FORMAT_F,
    "G": FORMAT_G,
    "H": FORMAT_H,
}

V2_COVER_FAMILIES: tuple[str, ...] = (
    "full_bleed",
    "editorial_split",
    "diptych",
    "curated_collage",
    "typography_first",
    "horizontal_cover",
    "artist_feature",
    "timeline_cover",
    "question_cover",
    "minimal_gallery",
)

V2_PALETTES: tuple[str, ...] = (
    "warm_ivory",
    "gallery_white",
    "charcoal",
    "ink_black",
    "deep_burgundy",
    "midnight_blue",
    "muted_olive",
    "cool_stone",
    "soft_sand",
)

ALLOWED_SOURCES: tuple[str, ...] = (
    "met",
    "aic",
    "cleveland",
    "rijksmuseum",
    "smk",
    "nga",
    "mia",
    "vam",
    "wellcome",
    "walters",
    "wikidata",
    "stadel",
    "jpsearch",
    "smithsonian",
    "europeana",
)

DEFAULT_SCORE_WEIGHTS: dict[str, int] = {
    "curiosity": 15,
    "thematic_link": 20,
    "visual_appeal": 15,
    "originality": 10,
    "save_potential": 10,
    "share_potential": 10,
    "source_reliability": 15,
    "completeness": 5,
}

MIN_SOURCE_RELIABILITY_SCORE = 10
MIN_THEMATIC_LINK_SCORE = 12


@dataclass(frozen=True)
class EditorialFamily:
    family_id: str
    label_en: str
    label_tr: str
    description_en: str
    description_tr: str
    default_format: str
    recommended_covers: tuple[str, ...]
    recommended_palettes: tuple[str, ...]


_INITIAL_FAMILIES: tuple[EditorialFamily, ...] = (
    EditorialFamily(
        family_id="artist_focus",
        label_en="Artist Focus",
        label_tr="Sanatci Odagi",
        description_en="Deep curatorial study of a single artist through verified works.",
        description_tr="Tek bir sanatcinin dogrulanmis eserleri uzerinden derin kuratoryel inceleme.",
        default_format="B",
        recommended_covers=("artist_feature", "full_bleed", "editorial_split"),
        recommended_palettes=("warm_ivory", "charcoal", "deep_burgundy"),
    ),
    EditorialFamily(
        family_id="specific_year",
        label_en="Specific Year",
        label_tr="Tek Bir Yil",
        description_en="Artworks created in one exact historical year across different studios.",
        description_tr="Ayni kesin yilda farkli atolyelerde uretilmis eserler.",
        default_format="C",
        recommended_covers=("timeline_cover", "typography_first", "minimal_gallery"),
        recommended_palettes=("ink_black", "warm_ivory", "cool_stone"),
    ),
    EditorialFamily(
        family_id="date_range_period",
        label_en="Period & Era",
        label_tr="Donem ve Cag",
        description_en="Visual culture of a bounded historical span or cultural era.",
        description_tr="Belirli bir tarihsel araligin veya kulturel cagin gorsel hafizasi.",
        default_format="C",
        recommended_covers=("timeline_cover", "editorial_split", "curated_collage"),
        recommended_palettes=("soft_sand", "warm_ivory", "charcoal"),
    ),
    EditorialFamily(
        family_id="historical_event",
        label_en="Historical Turning Point",
        label_tr="Tarihsel Donum Noktasi",
        description_en="How major historical shifts reshaped painting and visual life.",
        description_tr="Buyuk tarihsel donusumlerin resim sanatini nasil degistirdigi.",
        default_format="F",
        recommended_covers=("editorial_split", "timeline_cover", "typography_first"),
        recommended_palettes=("charcoal", "deep_burgundy", "cool_stone"),
    ),
    EditorialFamily(
        family_id="emotion_human",
        label_en="Human Emotion",
        label_tr="Insan Duygusu",
        description_en="Quiet psychological states and human gestures rendered in paint.",
        description_tr="Resimde yakalanan insani duygular, sessiz haller ve jestler.",
        default_format="E",
        recommended_covers=("question_cover", "full_bleed", "minimal_gallery"),
        recommended_palettes=("midnight_blue", "deep_burgundy", "warm_ivory"),
    ),
    EditorialFamily(
        family_id="atmosphere_aesthetic",
        label_en="Atmosphere & Light",
        label_tr="Atmosfer ve Isik",
        description_en="Weather, time of day, and sensory mood across museum collections.",
        description_tr="Hava durumu, gunun saati ve duyusal atmosfer odakli secki.",
        default_format="H",
        recommended_covers=("full_bleed", "horizontal_cover", "minimal_gallery"),
        recommended_palettes=("midnight_blue", "cool_stone", "muted_olive"),
    ),
    EditorialFamily(
        family_id="shared_motif",
        label_en="Shared Motif",
        label_tr="Ortak Motif",
        description_en="One recurring object, figure, or spatial threshold across artists.",
        description_tr="Farkli sanatcilarda tekrar eden tek bir nesne, figur veya mekan.",
        default_format="A",
        recommended_covers=("curated_collage", "full_bleed", "editorial_split"),
        recommended_palettes=("gallery_white", "warm_ivory", "soft_sand"),
    ),
    EditorialFamily(
        family_id="comparative_art",
        label_en="Comparative Reading",
        label_tr="Karsilastirmali Okuma",
        description_en="Side-by-side contrasts showing how different artists solved one subject.",
        description_tr="Ayni konunun farkli sanatcilar tarafindan nasil ele alindigini gosteren karsilastirma.",
        default_format="D",
        recommended_covers=("diptych", "editorial_split", "question_cover"),
        recommended_palettes=("gallery_white", "charcoal", "cool_stone"),
    ),
    EditorialFamily(
        family_id="art_movement",
        label_en="Art Movement",
        label_tr="Sanat Akimi",
        description_en="Defining visual language and turning points of an artistic movement.",
        description_tr="Bir sanat akiminin belirleyici gorsel dili ve kirilma noktalari.",
        default_format="F",
        recommended_covers=("curated_collage", "typography_first", "editorial_split"),
        recommended_palettes=("warm_ivory", "ink_black", "muted_olive"),
    ),
    EditorialFamily(
        family_id="geography_city",
        label_en="Place & City",
        label_tr="Sehir ve Cografya",
        description_en="Cities, waterways, and landscapes that shaped generations of painters.",
        description_tr="Kusaklar boyu ressamlara ilham veren sehirler, sular ve cografyalar.",
        default_format="A",
        recommended_covers=("horizontal_cover", "full_bleed", "curated_collage"),
        recommended_palettes=("soft_sand", "cool_stone", "warm_ivory"),
    ),
    EditorialFamily(
        family_id="artistic_technique",
        label_en="Technique & Craft",
        label_tr="Teknik ve Zanaat",
        description_en="Pigment, brushwork, lighting craft, and material choices up close.",
        description_tr="Boya, firca darbesi, isik teknigi ve malzeme tercihlerine yakin bakis.",
        default_format="G",
        recommended_covers=("editorial_split", "diptych", "minimal_gallery"),
        recommended_palettes=("ink_black", "charcoal", "gallery_white"),
    ),
    EditorialFamily(
        family_id="artist_biography",
        label_en="Artist Chapter",
        label_tr="Sanatci Biyografisi",
        description_en="A pivotal chapter, studio move, or late-career shift in an artist's life.",
        description_tr="Bir sanatcinin hayatindaki kritik bir donem, sehir degisimi veya gec evre.",
        default_format="B",
        recommended_covers=("artist_feature", "timeline_cover", "editorial_split"),
        recommended_palettes=("deep_burgundy", "warm_ivory", "charcoal"),
    ),
    EditorialFamily(
        family_id="visual_discovery",
        label_en="Visual Discovery",
        label_tr="Gorsel Kesif",
        description_en="Hidden details, overlooked corners, and compositional clues inside paintings.",
        description_tr="Tablolarin icindeki gizli ayrintilar, gozden kacan koseler ve kompozisyon ipuclari.",
        default_format="G",
        recommended_covers=("question_cover", "diptych", "minimal_gallery"),
        recommended_palettes=("ink_black", "gallery_white", "midnight_blue"),
    ),
    EditorialFamily(
        family_id="cross_cultural_dialogue",
        label_en="Cross-Cultural Dialogue",
        label_tr="Kulturler Arasi Diyalog",
        description_en="Parallel visual traditions meeting across East, West, and global trade routes.",
        description_tr="Dogu, Bati ve kuresel ticaret hatlari boyunca bulusan gorsel gelenekler.",
        default_format="D",
        recommended_covers=("diptych", "curated_collage", "editorial_split"),
        recommended_palettes=("muted_olive", "soft_sand", "deep_burgundy"),
    ),
    EditorialFamily(
        family_id="religion_sacred",
        label_en="Religion & Sacred Art",
        label_tr="Din ve Kutsal Sanat",
        description_en="Sacred iconography, devotional spaces, ritual objects, and spiritual traditions across faiths.",
        description_tr="Farkli inanclarda kutsal ikonografi, ibadet mekanlari, rituel nesneleri ve manevi gelenekler.",
        default_format="F",
        recommended_covers=("full_bleed", "editorial_split", "minimal_gallery"),
        recommended_palettes=("deep_burgundy", "charcoal", "warm_ivory"),
    ),
    EditorialFamily(
        family_id="philosophy_ideas",
        label_en="Philosophy & Ideas",
        label_tr="Felsefe ve Dusunce",
        description_en="Visual meditations on time, mortality, reason, perception, ethics, and the human condition.",
        description_tr="Zaman, olumluluk, akil, algi, etik ve insanlik durumu uzerine gorsel dusunceler.",
        default_format="E",
        recommended_covers=("question_cover", "editorial_split", "typography_first"),
        recommended_palettes=("ink_black", "charcoal", "cool_stone"),
    ),
    EditorialFamily(
        family_id="sociology_society",
        label_en="Sociology & Society",
        label_tr="Sosyoloji ve Toplum",
        description_en="Class, labor, urban modernity, domestic power, gender roles, and public rituals in art.",
        description_tr="Sanatta sinif, emek, kent modernitesi, ev ici guc, toplumsal cinsiyet ve kamusal rituel.",
        default_format="F",
        recommended_covers=("editorial_split", "full_bleed", "curated_collage"),
        recommended_palettes=("cool_stone", "charcoal", "soft_sand"),
    ),
)

EDITORIAL_FAMILIES: dict[str, EditorialFamily] = {
    fam.family_id: fam for fam in _INITIAL_FAMILIES
}


def register_editorial_family(
    family_id: str,
    *,
    label_en: str,
    label_tr: str,
    description_en: str,
    description_tr: str,
    default_format: str = "A",
    recommended_covers: Sequence[str] = ("full_bleed", "editorial_split"),
    recommended_palettes: Sequence[str] = ("warm_ivory", "charcoal"),
    overwrite: bool = False,
) -> EditorialFamily:
    """Register a new editorial content family in the global registry."""
    slug = re.sub(r"[^a-z0-9_]", "_", str(family_id or "").strip().lower()).strip("_")
    if not slug:
        raise ValueError("family_id must be a non-empty slug")
    if slug in EDITORIAL_FAMILIES and not overwrite:
        raise ValueError(f"Editorial family '{slug}' is already registered")
    fmt = str(default_format or "A").strip().upper()
    if fmt not in CAROUSEL_FORMATS:
        raise ValueError(f"Unsupported default_format '{fmt}'")
    family = EditorialFamily(
        family_id=slug,
        label_en=label_en.strip(),
        label_tr=label_tr.strip(),
        description_en=description_en.strip(),
        description_tr=description_tr.strip(),
        default_format=fmt,
        recommended_covers=tuple(recommended_covers),
        recommended_palettes=tuple(recommended_palettes),
    )
    EDITORIAL_FAMILIES[slug] = family
    return family


_BANNED_EXACT_TITLES: frozenset[str] = frozenset(
    {
        "quiet works from museum collections",
        "a collection of beautiful artworks",
        "exploring art through time",
        "masterpieces from different museums",
        "a journey through art",
        "timeless beauty",
        "beautiful paintings from museums",
        "famous artworks from around the world",
        "selected works from museum collections",
        "classic paintings through history",
    }
)

_BANNED_GENERIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(a\s+)?collection\s+of\s+(beautiful|great|famous|fine|museum|classic|wonderful|selected|curated|stunning)\s+"
        r"(artworks?|paintings?|works?|masterpieces?)$"
    ),
    re.compile(
        r"^(quiet|beautiful|famous|selected|curated|great|classic|fine|iconic)\s+"
        r"(works?|artworks?|paintings?|masterpieces?)\s+from\s+(different\s+|various\s+)?"
        r"(museum|museums|collections?|museum\s+collections?)$"
    ),
    re.compile(
        r"^(exploring|a\s+journey\s+through|journey\s+through|discovering)\s+art(\s+through\s+time|\s+history)?$"
    ),
    re.compile(r"^timeless\s+(beauty|art|masterpieces?|paintings?|works?)$"),
    re.compile(
        r"^masterpieces?\s+(of\s+art|from\s+(around\s+the\s+world|different\s+museums|museum\s+collections))$"
    ),
    re.compile(r"^(art|paintings?|artworks?)\s+from\s+(different\s+|various\s+)?museums?$"),
)


def is_generic_catalogue_title(title: str) -> bool:
    """Return True if a title is empty or matches banned generic museum-catalogue phrasing."""
    cleaned = normalize_text(title)
    if not cleaned:
        return True
    if cleaned in _BANNED_EXACT_TITLES:
        return True
    return any(pattern.fullmatch(cleaned) is not None for pattern in _BANNED_GENERIC_PATTERNS)


@dataclass(frozen=True)
class TopicScoreResult:
    total: int
    max_total: int
    threshold: int
    accepted: bool
    breakdown: dict[str, int]
    veto_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "max_total": self.max_total,
            "threshold": self.threshold,
            "accepted": self.accepted,
            "breakdown": dict(self.breakdown),
            "veto_reasons": list(self.veto_reasons),
        }


def _derive_default_breakdown(candidate: Mapping[str, Any], weights: Mapping[str, int]) -> dict[str, int]:
    """Deterministically estimate a score breakdown when candidate omits explicit scores."""
    title_en = str(candidate.get("title_en") or "").strip()
    description_en = str(candidate.get("description_en") or "").strip()
    criteria = candidate.get("selection_criteria") or {}
    sources = candidate.get("potential_sources") or ()
    category = str(candidate.get("category") or "").strip()

    has_specific_constraint = bool(
        criteria.get("artist")
        or criteria.get("exact_year")
        or criteria.get("year_range")
        or criteria.get("required_keywords")
    )
    valid_sources = [s for s in sources if s in ALLOWED_SOURCES]
    has_question_or_hook = ("?" in title_en) or bool(re.search(r"\b1[4-9]\d{2}\b", title_en)) or len(title_en.split()) >= 4

    raw = {
        "curiosity": 13 if has_question_or_hook and not is_generic_catalogue_title(title_en) else 8,
        "thematic_link": 17 if has_specific_constraint else 10,
        "visual_appeal": 13 if criteria.get("search_queries") else 9,
        "originality": 8 if category in EDITORIAL_FAMILIES and not is_generic_catalogue_title(title_en) else 5,
        "save_potential": 8 if has_specific_constraint else 6,
        "share_potential": 8 if len(title_en) <= 68 and not is_generic_catalogue_title(title_en) else 5,
        "source_reliability": 13 if len(valid_sources) >= 2 else (10 if len(valid_sources) == 1 else 6),
        "completeness": 5 if (title_en and description_en and criteria.get("search_queries")) else 2,
    }
    return {key: max(0, min(weights[key], int(raw.get(key, 0)))) for key in weights}


def score_topic_candidate(
    candidate: Mapping[str, Any],
    *,
    weights: Mapping[str, int] | None = None,
    threshold: int = 80,
) -> TopicScoreResult:
    """Score a topic candidate on the 100-point editorial rubric with hard vetoes."""
    active_weights = dict(DEFAULT_SCORE_WEIGHTS)
    if weights is not None:
        active_weights.update({k: int(v) for k, v in weights.items() if k in active_weights})

    provided = candidate.get("score_breakdown")
    if isinstance(provided, Mapping) and provided:
        derived = _derive_default_breakdown(candidate, active_weights)
        breakdown = {
            key: max(0, min(active_weights[key], int(provided.get(key, derived[key]))))
            for key in active_weights
        }
    else:
        breakdown = _derive_default_breakdown(candidate, active_weights)

    total = sum(breakdown.values())
    max_total = sum(active_weights.values())
    title_en = str(candidate.get("title_en") or "").strip()

    veto_reasons: list[str] = []
    if breakdown.get("source_reliability", 0) < MIN_SOURCE_RELIABILITY_SCORE:
        veto_reasons.append("source_reliability_below_minimum")
    if breakdown.get("thematic_link", 0) < MIN_THEMATIC_LINK_SCORE:
        veto_reasons.append("thematic_link_below_minimum")
    if is_generic_catalogue_title(title_en):
        veto_reasons.append("generic_catalogue_title")

    accepted = total >= threshold and not veto_reasons
    return TopicScoreResult(
        total=total,
        max_total=max_total,
        threshold=threshold,
        accepted=accepted,
        breakdown=breakdown,
        veto_reasons=tuple(veto_reasons),
    )


def load_topic_pool(path: Path = DEFAULT_TOPIC_POOL_PATH) -> list[dict[str, Any]]:
    """Load the curated topic pool JSON file."""
    pool_path = Path(path)
    if not pool_path.is_file():
        return []
    raw = json.loads(pool_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        topics = raw.get("topics", [])
    elif isinstance(raw, list):
        topics = raw
    else:
        topics = []
    return [dict(item) for item in topics if isinstance(item, Mapping)]


_APPROX_DATE_RE = re.compile(
    r"\b(?:ca\.?|circa|about|approx\.?|probably|before|after|early|mid|late|century|centuries)\b|\?",
    re.IGNORECASE,
)
_YEAR_RANGE_RE = re.compile(r"\b\d{4}\s*[-–—/]\s*\d{2,4}\b|\b\d{4}s\b")
_SINGLE_YEAR_RE = re.compile(r"\b(1[3-9]\d{2}|20[0-2]\d)\b")

_DISCOVERY_MOTIFS: dict[str, tuple[str, str, tuple[str, ...], str, str]] = {
    "moon": (
        "Nocturnes Under the Moon",
        "Ay Isigi Altinda Nokturler",
        ("moon", "moonlight", "moonlit", "lunar"),
        "atmosphere_aesthetic",
        "midnight_blue",
    ),
    "rain": (
        "Rain-Washed Streets in Painting",
        "Resimde Yagmurla Yikanan Sokaklar",
        ("rain", "rainy", "umbrella", "wet street"),
        "atmosphere_aesthetic",
        "cool_stone",
    ),
    "window": (
        "Quiet Figures Beside Open Windows",
        "Acik Pencerelerin Yanindaki Sessiz Figurler",
        ("window", "windowsill", "casement"),
        "shared_motif",
        "warm_ivory",
    ),
    "reading": (
        "The Quiet World of Readers in Paint",
        "Resimde Okumanin Sessiz Dunyasi",
        ("reading", "reader", "book", "letter"),
        "shared_motif",
        "soft_sand",
    ),
    "candlelight": (
        "Rooms Lit by a Single Candle",
        "Tek Bir Mumla Aydinlanan Odalar",
        ("candle", "candlelight", "candlelit", "lamplight"),
        "atmosphere_aesthetic",
        "ink_black",
    ),
    "sea": (
        "Changing Horizons of the Open Sea",
        "Acik Denizin Degisen Ufuklari",
        ("sea", "ocean", "seascape", "wave", "waves", "coast", "harbor"),
        "shared_motif",
        "cool_stone",
    ),
    "flowers": (
        "Still Lifes in Full Bloom",
        "Cicek Acan Natuormortlar",
        ("flower", "flowers", "floral", "bouquet", "vase", "blossom", "roses", "irises"),
        "shared_motif",
        "gallery_white",
    ),
    "winter": (
        "Winter Stillness Across Snowbound Landscapes",
        "Kar Altindaki Manzaralarda Kis Sessizligi",
        ("winter", "snow", "snowy", "ice", "frost", "skating"),
        "atmosphere_aesthetic",
        "cool_stone",
    ),
    "bridge": (
        "Bridges as Thresholds in Landscape Painting",
        "Manzara Resminde Esik Olarak Kopruler",
        ("bridge", "bridges", "viaduct", "footbridge"),
        "shared_motif",
        "muted_olive",
    ),
    "interior": (
        "Inside Quiet Domestic Rooms",
        "Sessiz Ev Iclerine Bakis",
        ("interior", "parlor", "parlour", "studio", "bedroom", "kitchen"),
        "atmosphere_aesthetic",
        "warm_ivory",
    ),
}


def _extract_exact_year_strict(date_str: Any) -> int | None:
    text = str(date_str or "").strip()
    if not text:
        return None
    if _APPROX_DATE_RE.search(text) or _YEAR_RANGE_RE.search(text):
        return None
    years = _SINGLE_YEAR_RE.findall(text)
    if len(years) != 1:
        return None
    return int(years[0])


def _discover_from_local_artworks(
    local_artworks: Sequence[Mapping[str, Any]],
    *,
    min_cluster_size: int = 4,
) -> list[dict[str, Any]]:
    """Deterministically discover exact-year, artist, and motif topic clusters from local metadata."""
    discovered: list[dict[str, Any]] = []
    if not local_artworks:
        return discovered

    year_buckets: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    artist_buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    artist_display: dict[str, Counter[str]] = defaultdict(Counter)
    motif_buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)

    for item in local_artworks:
        date_val = item.get("creation_date") or item.get("date") or item.get("year")
        exact_year = _extract_exact_year_strict(date_val)
        if exact_year is not None:
            year_buckets[exact_year].append(item)

        raw_artist = str(item.get("artist_name") or item.get("artist") or "").strip()
        norm_artist = normalize_artist_name(raw_artist)
        if norm_artist not in {"unknown", "unknown artist", "anonymous", "unidentified"}:
            if not re.match(r"^(after|follower|school|workshop|circle|manner|attributed)\b", norm_artist):
                artist_buckets[norm_artist].append(item)
                artist_display[norm_artist][raw_artist] += 1

        text_blob = normalize_text(
            " ".join(
                str(item.get(field) or "")
                for field in ("title", "description", "style_or_period", "medium", "department", "classification")
            )
            + " "
            + " ".join(str(t) for t in (item.get("tags") or ()))
            + " "
            + " ".join(str(s) for s in (item.get("subjects") or ()))
        )
        for motif_key, (_, _, keywords, _, _) in _DISCOVERY_MOTIFS.items():
            if any(re.search(rf"\b{re.escape(kw)}\b", text_blob) for kw in keywords):
                motif_buckets[motif_key].append(item)

    # 1. Exact year clusters
    for year, items in sorted(year_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(items) < min_cluster_size:
            continue
        sources = sorted({str(i.get("source") or "met") for i in items if str(i.get("source") or "") in ALLOWED_SOURCES}) or ["met", "aic"]
        breakdown = {
            "curiosity": 13,
            "thematic_link": 18,
            "visual_appeal": 13,
            "originality": 8,
            "save_potential": 9,
            "share_potential": 8,
            "source_reliability": 14,
            "completeness": 5,
        }
        discovered.append(
            {
                "topic_id": f"discovered_year_{year}",
                "title_en": f"What Artists Painted in {year}",
                "title_tr": f"{year} Yilinda Ressamlar Neler Resmetti",
                "category": "specific_year",
                "format_type": "C",
                "description_en": f"A verified snapshot of museum paintings dated precisely to {year}.",
                "description_tr": f"Kesin olarak {year} yilina tarihlenen muze resimlerinden olusan secki.",
                "selection_criteria": {
                    "search_queries": [str(year)],
                    "exact_year": year,
                    "min_works": 4,
                    "target_works": 6,
                },
                "potential_sources": sources,
                "cover_family": "timeline_cover",
                "palette": "ink_black",
                "estimated_slides": min(8, max(6, len(items) + 1)),
                "score_breakdown": breakdown,
                "editorial_score": sum(breakdown.values()),
                "verification_status": "verified_ready",
                "discovered_from_local_pool": True,
                "local_match_count": len(items),
            }
        )

    # 2. Single-artist clusters
    for norm_artist, items in sorted(artist_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(items) < min_cluster_size:
            continue
        display_name = artist_display[norm_artist].most_common(1)[0][0]
        slug = re.sub(r"[^a-z0-9]+", "_", norm_artist).strip("_")
        sources = sorted({str(i.get("source") or "met") for i in items if str(i.get("source") or "") in ALLOWED_SOURCES}) or ["met", "aic"]
        breakdown = {
            "curiosity": 12,
            "thematic_link": 19,
            "visual_appeal": 14,
            "originality": 7,
            "save_potential": 9,
            "share_potential": 8,
            "source_reliability": 14,
            "completeness": 5,
        }
        discovered.append(
            {
                "topic_id": f"discovered_artist_{slug}",
                "title_en": f"Key Works by {display_name}",
                "title_tr": f"{display_name} Eserlerinden Secmeler",
                "category": "artist_focus",
                "format_type": "B",
                "description_en": f"A focused look at {display_name} through verified public-domain works.",
                "description_tr": f"{display_name} uzerine dogrulanmis kamu mali eserlerden olusan odakli secki.",
                "selection_criteria": {
                    "search_queries": [display_name],
                    "artist": display_name,
                    "min_works": 4,
                    "target_works": 6,
                },
                "potential_sources": sources,
                "cover_family": "artist_feature",
                "palette": "warm_ivory",
                "estimated_slides": min(8, max(6, len(items) + 1)),
                "score_breakdown": breakdown,
                "editorial_score": sum(breakdown.values()),
                "verification_status": "verified_ready",
                "discovered_from_local_pool": True,
                "local_match_count": len(items),
            }
        )

    # 3. Motif / atmosphere clusters
    for motif_key, items in sorted(motif_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(items) < min_cluster_size:
            continue
        title_en, title_tr, keywords, cat, palette = _DISCOVERY_MOTIFS[motif_key]
        sources = sorted({str(i.get("source") or "met") for i in items if str(i.get("source") or "") in ALLOWED_SOURCES}) or ["met", "aic"]
        breakdown = {
            "curiosity": 13,
            "thematic_link": 17,
            "visual_appeal": 14,
            "originality": 8,
            "save_potential": 9,
            "share_potential": 8,
            "source_reliability": 13,
            "completeness": 5,
        }
        discovered.append(
            {
                "topic_id": f"discovered_motif_{motif_key}",
                "title_en": title_en,
                "title_tr": title_tr,
                "category": cat,
                "format_type": "A" if cat == "shared_motif" else "H",
                "description_en": f"Verified museum paintings connected by the {motif_key} motif.",
                "description_tr": f"{motif_key} motifi etrafinda bulusan dogrulanmis muze resimleri.",
                "selection_criteria": {
                    "search_queries": list(keywords[:3]),
                    "required_keywords": list(keywords),
                    "min_works": 4,
                    "target_works": 6,
                },
                "potential_sources": sources,
                "cover_family": "full_bleed" if cat == "atmosphere_aesthetic" else "curated_collage",
                "palette": palette,
                "estimated_slides": min(8, max(6, len(items) + 1)),
                "score_breakdown": breakdown,
                "editorial_score": sum(breakdown.values()),
                "verification_status": "verified_ready",
                "discovered_from_local_pool": True,
                "local_match_count": len(items),
            }
        )

    return discovered


def discover_topics(
    local_artworks: Sequence[Mapping[str, Any]] = (),
    *,
    memory: EditorialMemory | Sequence[Mapping[str, Any]] | None = None,
    limit: int = 20,
    category: str | None = None,
    pool_path: Path = DEFAULT_TOPIC_POOL_PATH,
    threshold: int = 80,
) -> list[dict[str, Any]]:
    """Combine curated topic pool and deterministic metadata discovery without LLM calls."""
    pool_topics = load_topic_pool(pool_path)
    discovered_topics = _discover_from_local_artworks(local_artworks)

    memory_entries: Sequence[Mapping[str, Any]]
    if isinstance(memory, EditorialMemory):
        memory_entries = memory.entries
    elif memory is not None:
        memory_entries = list(memory)
    else:
        memory_entries = ()

    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    accepted_candidates: list[dict[str, Any]] = []

    for raw_topic in [*discovered_topics, *pool_topics]:
        if category and str(raw_topic.get("category") or "").strip().lower() != category.strip().lower():
            continue

        topic_id = str(raw_topic.get("topic_id") or "").strip().lower()
        norm_title = normalize_text(str(raw_topic.get("title_en") or ""))
        if not topic_id or topic_id in seen_ids or norm_title in seen_titles:
            continue

        score_result = score_topic_candidate(raw_topic, threshold=threshold)
        if not score_result.accepted:
            continue

        if memory_entries:
            rep = check_repetition(raw_topic, (), memory_entries)
            if rep.blocked:
                continue

        enriched = dict(raw_topic)
        enriched["editorial_score"] = score_result.total
        enriched["score_breakdown"] = dict(score_result.breakdown)
        seen_ids.add(topic_id)
        seen_titles.add(norm_title)
        accepted_candidates.append(enriched)

    accepted_candidates.sort(
        key=lambda t: (
            -int(t.get("editorial_score", 0)),
            0 if t.get("discovered_from_local_pool") else 1,
            0 if t.get("verification_status") == "verified_ready" else 1,
            str(t.get("topic_id", "")),
        )
    )
    return accepted_candidates[: max(0, int(limit))]
