"""Pure Walters Art Museum creator ID, role, and attribution resolver.

Uses only official Walters Art Museum open-data tables (``creators.csv``,
``relationships.csv``, and ``art.csv`` from ``WaltersArtMuseum/api-thewalters-org``)
to resolve numeric creator IDs into structured producer facts, attribution
qualifiers, cultural attributions, and visual-authorship display lines.
"""

from __future__ import annotations

import csv
import html
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

CREATOR_ID_PATTERN = re.compile(r"^[\d\s|;,]*\d[\d\s|;,]*$")

VALID_PRODUCER_ROLES: frozenset[str] = frozenset(
    {
        "artist",
        "painter",
        "illuminator",
        "calligrapher",
        "author",
        "poet",
        "scribe",
        "workshop",
        "engraver",
        "printmaker",
        "photographer",
        "publisher",
        "maker",
        "unspecified",
    }
)

NON_VISUAL_ROLES: frozenset[str] = frozenset({"author", "poet", "scribe", "publisher"})

# In manuscripts and books the Walters lists authors, translators and scribes next to
# illuminators; without an explicit visual role a creator there is not shown as the artist.
_TEXT_OBJECT_MARKERS: tuple[str, ...] = ("manuscript", "rare books", "binding")


def _is_text_object(classification: str, object_name: str) -> bool:
    text = f"{classification} {object_name}".lower()
    return any(marker in text for marker in _TEXT_OBJECT_MARKERS)


def _shows_as_artist(role: str, *, text_object: bool) -> bool:
    if role in NON_VISUAL_ROLES:
        return False
    return not (role == "unspecified" and text_object)

# Keep aligned with src/library_collectors.py ATTRIBUTION_ROLES.
ATTRIBUTION_PREFIXES: dict[str, str] = {
    "attributed to": "Attributed to",
    "copy after": "Copy after",
    "after": "After",
    "workshop of": "Workshop of",
    "follower of": "Follower of",
    "circle of": "Circle of",
    "school of": "School of",
    "manner of": "Manner of",
    "studio of": "Studio of",
    "imitator of": "Imitator of",
}

_SORTED_ATTRIBUTION_PREFIXES: tuple[tuple[str, str], ...] = tuple(
    sorted(ATTRIBUTION_PREFIXES.items(), key=lambda kv: -len(kv[0]))
)

_EVIDENCE_SUFFIX_RE = re.compile(
    r"\s*\((signed(?: by artist)?|gesigneerd|mentioned on object)\)\s*$",
    re.IGNORECASE,
)

# Official Walters creators.csv entries that represent cultural, regional, or
# generic anonymous attributions rather than a named individual or workshop.
CULTURE_ANONYMOUS_NAMES: frozenset[str] = frozenset(
    {
        "African",
        "American",
        "Anonymous",
        "Armenian",
        "Austrian",
        "Belgian",
        "British",
        "Burmese",
        "Byzantine",
        "Cambodian",
        "Catholic Church",
        "Chinese",
        "Coptic",
        "Cremona",
        "Cretan",
        "Cypriot",
        "Danish",
        "Dutch",
        "Egyptian",
        "English",
        "Ethiopian",
        "European",
        "Ferrara",
        "Flemish",
        "Florentine",
        "Franco-Flemish",
        "French",
        "German",
        "Greek",
        "Indian",
        "Inju Shiraz",
        "Iranian",
        "Islamic",
        "Italian",
        "Japanese",
        "Korean",
        "Kutani",
        "Lombardy",
        "Marchigian",
        "Mongolian",
        "Nanking School",
        "Nepalese",
        "Netherlandish",
        "Nigerian",
        "Northern European",
        "Norwich School",
        "Parma",
        "Persian",
        "Peruvian",
        "Roman",
        "Romagna",
        "Russian",
        "Scandinavian",
        "School of Pisa",
        "School of Tuscany",
        "Sienese",
        "Spanish",
        "Stroganov School",
        "Swedish",
        "Swiss",
        "Thai",
        "Tibetan",
        "Turkish",
        "Umbrian",
        "Unidentified",
        "Unknown",
        "Unknown Artist",
        "Venetian",
        "Veneto-Byzantine",
        "Verona",
        "Zhe [Che] School",
    }
)

_NON_CULTURE_PLACEHOLDERS: frozenset[str] = frozenset(
    {"Anonymous", "Catholic Church", "Unidentified", "Unknown", "Unknown Artist"}
)


@dataclass(frozen=True)
class WaltersCreator:
    creator_id: str
    name: str
    sort_name: str = ""
    date: str = ""
    creator_url: str = ""
    biography: str = ""


@dataclass(frozen=True)
class WaltersProducer:
    creator_id: str | None
    name: str
    display_name: str
    role: str
    attribution_qualifier: str | None = None
    creator_url: str = ""


@dataclass(frozen=True)
class WaltersResolution:
    raw_value: str
    creator_ids: tuple[str, ...]
    status: str  # named_visual | author_only_manuscript | culture_only | unknown | unresolvable
    artist_name: str
    producers: tuple[WaltersProducer, ...]
    visual_producers: tuple[WaltersProducer, ...]
    culture_attributions: tuple[str, ...]
    attribution_qualifiers: tuple[str, ...]
    attribution_evidence: tuple[str, ...]
    unresolved_ids: tuple[str, ...]


@dataclass(frozen=True)
class WaltersRoleIndex:
    """Precomputed creator role lookups derived from official Walters CSVs."""

    creator_roles: Mapping[str, str]
    object_creator_roles: Mapping[tuple[str, str], str]


def clean_creator_name(name: str) -> str:
    """Normalize whitespace and fix unmatched trailing closing parentheses."""
    cleaned = re.sub(r"\s+", " ", str(name or "")).strip()
    if cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
        cleaned = cleaned[:-1].strip()
    return cleaned


def load_walters_creator_map_from_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, WaltersCreator]:
    """Build creator_id -> WaltersCreator from parsed creators.csv rows."""
    mapping: dict[str, WaltersCreator] = {}
    for row in rows:
        cid = str(row.get("id") or "").strip()
        if not cid.isdigit():
            continue
        mapping[cid] = WaltersCreator(
            creator_id=cid,
            name=clean_creator_name(str(row.get("name") or "")),
            sort_name=str(row.get("sort_name") or "").strip(),
            date=str(row.get("date") or "").strip(),
            creator_url=str(row.get("CreatorURL") or "").strip(),
            biography=str(row.get("biography") or "").strip(),
        )
    return mapping


def load_walters_creator_map(csv_path: Path) -> dict[str, WaltersCreator]:
    """Load official Walters creators.csv keyed by numeric CreatorID."""
    csv.field_size_limit(10_000_000)
    with csv_path.open(encoding="utf-8", errors="replace", newline="") as fh:
        return load_walters_creator_map_from_rows(csv.DictReader(fh))


_CREATOR_MAP_CACHE: dict[tuple[str, int], dict[str, WaltersCreator]] = {}
_ROLE_INDEX_CACHE: dict[
    tuple[tuple[str, int], tuple[str, int], tuple[str, int] | None],
    WaltersRoleIndex,
] = {}


def _file_cache_key(path: Path) -> tuple[str, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), st.st_mtime_ns)


def get_cached_walters_creator_map(csv_path: Path) -> dict[str, WaltersCreator] | None:
    """Return a module-cached creator map keyed by ``(resolved_path, mtime_ns)``, or ``None`` if absent."""
    key = _file_cache_key(csv_path)
    if key is None:
        return None
    cached = _CREATOR_MAP_CACHE.get(key)
    if cached is not None:
        return cached
    loaded = load_walters_creator_map(csv_path)
    _CREATOR_MAP_CACHE[key] = loaded
    return loaded


def load_parent_book_map_from_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Map child/folio ObjectID -> parent book/parent ObjectIDs from relationships.csv."""
    parents: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        a1 = str(row.get("art1") or "").strip()
        a2 = str(row.get("art2") or "").strip()
        r1 = str(row.get("relationship1") or "").strip()
        r2 = str(row.get("relationship2") or "").strip()
        if not a1 or not a2:
            continue
        if (r1 == "Book" and r2 == "Part of a Book") or (r1 == "Parent" and r2 == "Child"):
            if a1 not in parents[a2]:
                parents[a2].append(a1)
        elif (r2 == "Book" and r1 == "Part of a Book") or (r2 == "Parent" and r1 == "Child"):
            if a2 not in parents[a1]:
                parents[a1].append(a2)
    return dict(parents)


def load_parent_book_map(csv_path: Path) -> dict[str, list[str]]:
    """Load child -> parent ObjectID mapping from official relationships.csv."""
    csv.field_size_limit(10_000_000)
    with csv_path.open(encoding="utf-8", errors="replace", newline="") as fh:
        return load_parent_book_map_from_rows(csv.DictReader(fh))


def _strip_official_html(text: str) -> str:
    cleaned = re.sub(
        r"<p>For the latest information about this object.*?</p>",
        "",
        str(text or ""),
        flags=re.DOTALL | re.IGNORECASE,
    )
    cleaned = html.unescape(re.sub(r"<[^>]+>", " ", cleaned))
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_manuscript_record(classification: str, object_name: str) -> bool:
    blob = f"{classification} {object_name}".lower()
    return (
        "manuscript" in blob
        or "incunab" in blob
        or "codex" in blob
        or object_name.strip().lower() == "books"
    )


def _split_attribution_and_evidence(raw_name: str) -> tuple[str, str | None, str | None]:
    """Extract attribution qualifier prefix and evidence suffix from a name string."""
    name = clean_creator_name(raw_name)
    evidence: str | None = None
    m_ev = _EVIDENCE_SUFFIX_RE.search(name)
    if m_ev:
        evidence = m_ev.group(1).strip().lower()
        name = name[: m_ev.start()].strip()

    low = name.lower()
    for prefix, _canon in _SORTED_ATTRIBUTION_PREFIXES:
        token = f"{prefix} "
        if low.startswith(token):
            bare = name[len(token) :].strip()
            if bare:
                return bare, prefix, evidence
    return name, None, evidence


def _name_aliases(creator: WaltersCreator) -> list[str]:
    """Derive deterministic textual aliases from a creator's official name."""
    bare, _, _ = _split_attribution_and_evidence(creator.name)
    aliases = [bare]
    no_br = re.sub(r"\s+", " ", re.sub(r"[\[\(].*?[\]\)]", "", bare)).strip()
    if no_br and no_br not in aliases:
        aliases.append(no_br)
    stripped = bare.replace("'", "").replace("`", "").replace("‘", "").replace("’", "")
    if stripped != bare:
        aliases.append(stripped)
    for item in list(aliases):
        folded = (
            item.replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ó", "o")
            .replace("ú", "u")
            .replace("ô", "o")
            .replace("â", "a")
            .replace("î", "i")
            .replace("û", "u")
            .replace("ê", "e")
            .replace("ü", "u")
            .replace("ö", "o")
            .replace("ä", "a")
            .replace("ç", "c")
            .replace("š", "s")
        )
        if folded not in aliases:
            aliases.append(folded)
    words = [w.strip(",.() ") for w in bare.split() if len(w.strip(",.() ")) >= 4]
    if len(words) >= 2:
        last2 = " ".join(words[-2:])
        if last2 not in aliases:
            aliases.append(last2)
    skip_single = {
        "ibn", "bin", "abu", "abd", "ali", "muhammad", "ahmad", "hasan", "husayn", "shaykh",
        "master", "saint", "bishop", "pope", "duke", "king", "john", "peter", "william", "jean",
        "giovanni", "francesco", "mirza", "khan", "shah", "blind", "elder", "younger", "roman",
        "greek", "caesarea", "seville", "autun", "tyre", "hippo", "carthage", "fleury", "pistoia",
        "bologna", "siena", "paris", "rome", "company", "group", "school", "shiraz", "tabriz",
    }
    for word in reversed(words):
        if len(word) >= 5 and word.lower() not in skip_single and word not in aliases:
            aliases.append(word)
            break

    # Transliterations used across Walters art.csv catalog descriptions.
    extra_variants: dict[str, tuple[str, ...]] = {
        "Francesco Petrarca": ("Petrarch",),
        "Dirc van Delft": ("Dirc van Delf",),
        "Honorius of Autun": ("Honorius Augustodunensis",),
        "Walter of Châtillon": ("Walter of Cha^tillon",),
        "Pietro Andrea Mattioli": ("Pietro Andrea Matthioli",),
        "Heinrich Seuse": ("Henry Suso",),
        "Khatchatur of Khizan": ("Xac`atur",),
        "Hovannes Vardapet": ("Yohannes Vardapet",),
        "Lukas of Cyprus": ("Luke the Cypriot",),
        "Mätre Krestos": ("Matre Krestos",),
        "Khayr Allah Khayri Jawush Zadah": ("Heyrullah Heyri Çavuszade",),
        "T'oros Roslin": ("Toros Roslin",),
        "Pir Hussein al-Katib Shirazi": ("Pir Husayn al-Katib al-Shirazi",),
        "Abu al-Fadl 'Iyad ibn Musá al-Yahsubi al-Bahili": ("'Iyad al-Yashubi", "'Iyad al-Yahsubi"),
        "Abu al-Fadl 'Iyad ibn Musá ibn 'Iyad al-Yashubi": ("'Iyad al-Yashubi", "'Iyad al-Yahsubi"),
        "Jamal al-Din Muhammad al-Siddiqi al-Isfahani": ("Jamal al-Din ibn Muhammad al-Siddiqi al-Isfahani",),
        "Alisher Navoi": ("'Ali Šir Neva'i",),
        "Muhammad `Ali Naqqash Mashhadi": ("Muhammad 'Ali Mashhadi",),
        "Sa'di": ("Sa`di", "Sa'di"),
        "Nur al-Din `Abd al-Rahman ibn Ahmad Jami": ("Jami",),
        "Jalal al-Din Rumi, Maulana": ("Jalal al-Din Rumi",),
        "Zakariya ibn Muhammad Qazwini": ("Zakariya al-Qazwini", "Zakariya' al-Qazwini"),
        "Didymus, the Blind": ("Didymus the Blind",),
        "Saint Augustine, Bishop of Hippo": ("Augustine",),
        "Saint Bede, the Venerable": ("Bede",),
        "Saint Abbo of Fleury": ("Abbo of Fleury",),
        "William, of Saint-Thierry, Abbot of Saint-Thierry": ("William of St. Thierry",),
        "Hugo, of Saint-Victor": ("Hugh of St. Victor",),
        "Master of the Privileges of Ghent and Flanders": ("Master of the Ghent Privileges",),
        "Gold Scrolls Group": ("Masters of the Gold Scrolls",),
        "Master of Zweder van Culemborg": ("Masters of Zweder van Culemborg",),
        "Muhammad Husayn Zarrin Qalam": ("Muhammad Husayn al-Kashmiri", "Zarrin Qalam"),
        "Matthew, Metropolitan of Myra": ("Metropolitan Matthew of Myra",),
        "Yaziji zadah": ("Yaziji-zadah",),
        "Mir `Abd Allah Katib Katib": ("'Abd Allah Mushkin Qalam",),
        "Abu al-Hasan Nadir al-al-Zaman": ("Abu al-Hasan",),
        "'Ali Quli ibn Qadr ibn Nur[...] Barrak (?)": ("'Ali Quli Barrak",),
        "Muhammad ibn Ahmad `Assar Tabrizi": ('Muhammad ibn Ahmad "Assar Tabrizi',),
        "Nur al-Din Hilali Jaghata'i": ("Nur al-Din Hilali",),
        "Ahmad ibn Muhammad Ghaffari": ("Ahmad Ghaffari",),
        "Zayn al-Din Isma'il ibn Hasan al-Jurjani": ("Zayn al-Din al-Jurjani",),
        "Ahmad ibn Muhammad ibn 'Ali al-Muqri al Fayyumi": ("Ahmad ibn Muhammad al-Muqri al-Fayyumi",),
        "Muhammad Riza Naw'i Khabushani": ("Naw'i Khabushani",),
        "Tavakkul Bik (Beg) valad Tulak Bik (Beg) Husayni": ("Tavakkul Beg Husayni",),
        "William de Brailes": ("W. de Brailes",),
        "Gilbertus Universalis": ("Gilbert of Auxerre",),
        "Atai": ("'Ata'i", "Ata'i"),
        "Cosmas, Indicopleustes": ("Cosmas Indicopleustes",),
        "Abu al-Fazl ibn Mubarak": ("Abu'l Fazl",),
        "Habib Allah ibn Dust Muhammad al-Khuwarizmi": ("Habib Allah ibn Dust Muhammad al-Khwarizmi",),
        "Zayn al-'Abidin bin ar-Rahman al-Jami": ('Zayn al-"Abidin', 'Zayn al-"Abidin "Abd al-Rahman al-Jami'),
        "Riza 'Abbasi": ("Riza-'i 'Abbasi", "Riza 'Abbasi"),
        "Johann Andreas Pfeffel": ("Pfeffel",),
        "Johann Baptist Klauber": ("Klauber",),
        "Joseph Sebastian Klauber": ("Klauber",),
    }
    for extra in extra_variants.get(bare, ()):
        if extra not in aliases:
            aliases.append(extra)
    return [a for a in dict.fromkeys(aliases) if len(a) >= 4]


_MS_ONLY_ROLES: frozenset[str] = frozenset({"poet", "author", "calligrapher", "scribe"})
_NO_SCRIBAL_VERB = r"(?:(?!\b(?:written|copied|transcribed|completed|executed|illuminated|illustrated)\b)[^.;:])"

_ROLE_DESCRIPTION_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "maker",
        (r"\b(?:rebound|bound)\b[^.;:]{0,55}\bby\s+(?:the\s+[^.,;:]{0,25}\s+)?{alias}",),
    ),
    (
        "poet",
        (
            f"(?:poems?|poetry|masnavi|masnavi-i ma'navi|divan|diwan|khamsah|quintet|shahnamah|qasidat|timurnamah|iskendername|hamse)\\b{_NO_SCRIBAL_VERB}{{0,65}}\\b(?:of|by)\\s+(?:the\\s+[^.,;:]{{0,35}}\\s+)?{{alias}}",
            r"\b(?:persian|turkish|ottoman|sufi|mystic|famous|eminent)?\s*poet\s+(?:and\s+(?:scholar|hagiographer)\s+)?(?:[^.,;:]{0,35}\s+)?{alias}",
            r"{alias}\s*(?:\([^)]+\))?,?\s+(?:poet|the\s+poet)\b",
        ),
    ),
    (
        "author",
        (
            f"(?:treatises?|texts?|chronicles?|history|commentar(?:y|ies)|gloss(?:es)?|supergloss|translations?|abridgments?|compendium|encyclopedia|dictionary|prayers?|sermons?|satires|decretum|decretales|writings|prefaces?|paraphrase|apophthegms|story|tuhfat)\\b{_NO_SCRIBAL_VERB}{{0,75}}\\b(?:of|by|attributed to|ascribed to)\\s+(?:[^.,;:]{{0,35}}\\s+)?{{alias}}",
            f"(?:great\\s+|famous\\s+)?work\\b{_NO_SCRIBAL_VERB}{{0,40}}\\bby\\s+(?:[^.,;:]{{0,25}}\\s+)?{{alias}}",
            f"\\b(?:version|copy|translation)\\s+of\\b{_NO_SCRIBAL_VERB}{{0,75}}\\bby\\s+{{alias}}",
            r"\b(?:composed|authored|compiled|translated)\s+(?:in prose\s+)?by\s+(?:[^.,;:]{0,25}\s+)?{alias}",
            r"{alias}\s+(?:first\s+composed|translated)\b",
            r"\bwritten\s+by\s+(?:a\s+learned\s+dominican,\s+|the\s+(?:learned|author|chronicler|historian|theologian)[^.,;:]{0,30}\s+|[^.,;:]{0,30}(?:counselor|chamberlain|archdeacon|chancellor|scholar|writer)\s+){alias}",
            r"{alias}(?:'s|’s)\s+(?:[^.;:]{0,20}\b)?(?:shahnamah|khamsah|masnavi|divan|decretum|historia|estoire|satires|commentar|text|work|writings|translation|canon|liber|graecismus)",
            r"\b(?:early\s+christian\s+writers?\s+such\s+as|authors?\s+such\s+as|works\s+by)\s+[^.;:]*{alias}",
            r"{alias}\s*(?:\([^)]+\))?,?\s+(?:author|historian|theologian|scholar|writer)\b",
            r"\battributed to\s+{alias}\s*,\s*the\s+text\b",
            r"\bsayings\b[^.;:]{0,60}\battributed to\s+(?:[^.,;:]{0,30}\s+)?{alias}",
        ),
    ),
    (
        "calligrapher",
        (
            r"\b(?:calligrapher|master calligraphers?)[^.;:]{0,80}{alias}",
            r"{alias}[^.,;:]{0,45}\b(?:calligrapher|zarrin qalam|golden pen|mushkin qalam)\b",
            r"\bcalligraphy\s+(?:written\s+in\s+[^.,;:]{0,25}\s+)?by\s+{alias}",
            r"\bdiploma/certificate\s+\(ijazah\)\s+granted\s+to\s+[^.;:]*{alias}",
        ),
    ),
    (
        "scribe",
        (
            r"\b(?:copied|transcribed|penned|completed|executed)\s+(?:in\s+[^.;:]{0,55}\s+)?by\s+(?:the\s+(?:royal\s+)?scribe\s+)?{alias}",
            r"\b(?:made|copied)\s+from\s+[^.;:]{0,40}\bby\s+{alias}",
            r"\b(?:scribe|royal scribe|greek scribes?)\b[^.;:]{0,40}{alias}",
            r"{alias}[^.,;:]{0,25}\bscribe\b",
            r"\bwritten\s+(?:in\s+\d+\s+columns\s+)?(?:in\s+black\s+ink\s+)?(?:in\s+[^.;:]{0,55}\s+)?(?:at\s+[^.,;:]{0,30}\s+)?by\s+(?:a\s+certain\s+monk\s+|the\s+scribe\s+)?{alias}(?:\s+in\s+\d|,|\s+and\s+illuminated)",
            r"\bwritten\s+in\s+(?:black\s+|gold\s+|vocalized\s+)?(?:nasta['\"`]?liq|naskh|thuluth|muhaqqaq|maghribi|ruq['\"`]?ah)\s+script\b[^.;:]{0,60}\bby\s+(?:[^.,;:]{0,40}\s+)?{alias}",
            r"\b(?:text|codex|manuscript)\s+was\s+(?:written|completed|copied)\s+(?:in\s+[^.,;:]{0,45}\s+)?by\s+{alias}",
            r"\bname of the scribe,\s*{alias}",
        ),
    ),
    (
        "illuminator",
        (
            r"\billuminated\s+by\s+(?:the\s+[^.,;:]{0,25}\s+)?{alias}",
            r"\b(?:illuminator|limner)\s+{alias}",
            r"{alias}[^.;:]{0,40}\b(?:illuminator|limner)\b",
            r"\billuminations?\s+(?:by|attributed to|in the style of)\s+{alias}",
            r"\bfrontispiece\s+signed\s+by\s+{alias}",
        ),
    ),
    (
        "painter",
        (
            r"\b(?:illustrated\s+(?:with\s+[^.,;:]{0,25}\s+)?by|(?:over-painting|double-page illustration|miniatures?|paintings?|drawings?|bible pictures)\b[^.,;:]{0,35}\b(?:by|attributed to|ascribed to))\s+(?:the\s+[^.,;:]{0,35}\s+)?{alias}",
            r"\billustrations\s+(?:bear\s+ascriptions\s+to|attributed\s+to)\s+[^.;:]*{alias}",
            r"\b(?:artists?|painters?):\s+[^.;:]*{alias}",
            r"\bexecuted\s+by\s+(?:the\s+[^.,;:]{0,35}\s+)?{alias}",
            r"{alias}\s*,?\s*(?:\([^)]+\))?\s*,?\s*(?:an?\s+|the\s+)?(?:[a-z]+\s+){0,3}\b(?:painter|artist)\b",
            r"(?:work of|'amal-i)\s+(?:the\s+humble\s+)?{alias}",
            r"\b\d+\s+of which are ascribed to\s+[^.;:]*{alias}",
        ),
    ),
    (
        "engraver",
        (r"\b(?:engraved|engravings?)\s+(?:[^.,;:]{0,30}\s+)?\bby\s+{alias}",),
    ),
    (
        "publisher",
        (r"\b(?:printed|published)\s+(?:[^.,;:]{0,30}\s+)?\bby\s+{alias}",),
    ),
)

_ROLE_WORDS_IN_DATE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("poet", re.compile(r"\bpoet\b", re.IGNORECASE)),
    ("painter", re.compile(r"\bpainter\b", re.IGNORECASE)),
    ("illuminator", re.compile(r"\billuminator\b", re.IGNORECASE)),
    ("calligrapher", re.compile(r"\bcalligrapher\b", re.IGNORECASE)),
    ("scribe", re.compile(r"\bscribe\b", re.IGNORECASE)),
    ("engraver", re.compile(r"\bengraver\b", re.IGNORECASE)),
    ("printmaker", re.compile(r"\bprintmaker\b", re.IGNORECASE)),
    ("photographer", re.compile(r"\bphotographer\b", re.IGNORECASE)),
    ("publisher", re.compile(r"\b(?:publisher|printer)\b", re.IGNORECASE)),
    ("author", re.compile(r"\bauthor\b", re.IGNORECASE)),
)


def _structural_creator_role(creator: WaltersCreator, *, is_manuscript: bool) -> str | None:
    """Infer role strictly from creators.csv fields (`name`, `sort_name`, `date`, `biography`)."""
    bare, _, _ = _split_attribution_and_evidence(creator.name)
    if bare in CULTURE_ANONYMOUS_NAMES:
        return None
    sn_low = creator.sort_name.lower()
    dt = creator.date
    dt_low = dt.lower()
    bio_low = creator.biography.lower()

    if re.search(r"\b(group|company|& son|and son|& co\.|et engelmann)\b", bare, re.IGNORECASE) or bare.startswith("Masters of "):
        return "workshop"
    if bare.startswith("Miniatore di ") or "Mudhahhib" in bare or "Muzahhib" in bare:
        return "illuminator"
    if (
        bare.endswith(" Painter")
        or sn_low.endswith(" painter")
        or "Musawwir" in bare
        or "Musavvir" in bare
        or "Naqqash" in bare
        or "Forger" in bare
    ):
        return "painter"
    if bare.startswith("Master ") or bare.endswith(" Master"):
        return "illuminator" if is_manuscript else "painter"

    for role, pat in _ROLE_WORDS_IN_DATE:
        if pat.search(dt):
            return role

    if bio_low:
        if "painter" in bio_low or "painting" in bio_low:
            return "painter"
        if "sculptor" in bio_low:
            return "maker"

    if is_manuscript:
        if re.search(r"\b\d+\s*BC\b|\bBCE\b", dt_low, re.IGNORECASE):
            return "author"
        years = [int(y) for y in re.findall(r"\b(\d{3,4})\b", dt)]
        if years and max(years) < 700 and "AH/" not in dt:
            return "author"
    return None


def _match_roles_in_text(
    creator: WaltersCreator,
    text: str,
    *,
    is_manuscript: bool = True,
    aliases: Iterable[str] | None = None,
) -> Counter[str]:
    hits: Counter[str] = Counter()
    if not text:
        return hits
    alias_list = list(aliases) if aliases is not None else _name_aliases(creator)
    low = text.lower()
    if not any(a.lower() in low for a in alias_list):
        return hits
    for role, pats in _ROLE_DESCRIPTION_PATTERNS:
        if not is_manuscript and role in _MS_ONLY_ROLES:
            continue
        for pat in pats:
            matched = False
            for alias in alias_list:
                if alias.lower() in low and re.search(pat.replace("{alias}", re.escape(alias)), text, re.IGNORECASE):
                    hits[role] += 1
                    matched = True
                    break
            if matched:
                break
    return hits


def _pick_best_role(hits: Counter[str]) -> str | None:
    if not hits:
        return None
    if hits["maker"]:
        return "maker"
    # More specific role wins ties cleanly.
    priority = (
        "calligrapher",
        "illuminator",
        "painter",
        "poet",
        "scribe",
        "author",
        "engraver",
        "printmaker",
        "photographer",
        "publisher",
        "workshop",
        "artist",
    )
    best_count = max(hits.values())
    top = {r for r, c in hits.items() if c == best_count}
    if len(top) == 1:
        return next(iter(top))
    if "poet" in hits and "author" in hits and top <= {"poet", "author"}:
        return "poet"
    for r in priority:
        if r in top:
            return r
    return hits.most_common(1)[0][0]


def infer_role_from_object_metadata(
    creator: WaltersCreator,
    *,
    classification: str = "",
    object_name: str = "",
    title: str = "",
    description: str = "",
    parent_descriptions: Iterable[str] = (),
) -> str:
    """Determine a creator's lowercase role from official Walters data; fallback 'unspecified'."""
    is_ms = _is_manuscript_record(classification, object_name)
    struct = _structural_creator_role(creator, is_manuscript=is_ms)
    if struct is not None:
        return struct

    combined_texts = [t for t in (f"{title}. {_strip_official_html(description)}".strip(". "), *(_strip_official_html(p) for p in parent_descriptions)) if t]
    hits: Counter[str] = Counter()
    for text in combined_texts:
        hits.update(_match_roles_in_text(creator, text, is_manuscript=is_ms))
    picked = _pick_best_role(hits)
    if picked is not None:
        return picked

    oname_low = object_name.lower()
    if not is_ms and "holograph" not in oname_low and "album" not in oname_low:
        if "photograph" in oname_low:
            return "photographer"
        if any(
            tok in oname_low
            for tok in (
                "painting", "watercolor", "miniature", "icon", "scroll",
                "tondi", "altarpiece", "predella", "cassoni", "emakimono",
                "kakemono", "fresco", "pastel", "screen", "fusuma",
            )
        ):
            return "painter"
        if any(tok in oname_low for tok in ("drawing", "sketch")):
            return "artist"
    elif not is_ms and "album" in oname_low:
        if any(tok in oname_low for tok in ("painting", "watercolor")) and "folio" not in oname_low:
            return "painter"

    return "unspecified"


class _RoleIndexAccumulator:
    """Incremental accumulator for building ``WaltersRoleIndex`` without retaining CSV rows."""

    def __init__(self, creator_map: Mapping[str, WaltersCreator]) -> None:
        self.creator_map = creator_map
        self.creator_hits: dict[str, Counter[str]] = defaultdict(Counter)
        self.creator_is_ms: dict[str, bool] = {}
        self.obj_creator_roles: dict[tuple[str, str], str] = {}
        self.alias_cache: dict[str, list[str]] = {}
        self.parent_hit_cache: dict[tuple[str, str, bool], Counter[str]] = {}

    def process_row(
        self,
        oid: str,
        raw_creators: str,
        cls: str,
        oname: str,
        own_text: str,
        parent_ids: Iterable[str],
        get_parent_text: Any,
    ) -> None:
        if not raw_creators or not CREATOR_ID_PATTERN.match(raw_creators):
            return
        is_ms = _is_manuscript_record(cls, oname)
        pids = list(parent_ids)
        for cid in [p.strip() for p in re.split(r"[|;,]", raw_creators) if p.strip()]:
            creator = self.creator_map.get(cid)
            if creator is None:
                continue
            bare, _, _ = _split_attribution_and_evidence(creator.name)
            if bare in CULTURE_ANONYMOUS_NAMES:
                continue
            self.creator_is_ms[cid] = self.creator_is_ms.get(cid, False) or is_ms
            struct = _structural_creator_role(creator, is_manuscript=is_ms)
            if struct is not None:
                self.obj_creator_roles[(oid, cid)] = struct
                self.creator_hits[cid][struct] += 1
                continue
            aliases = self.alias_cache.get(cid)
            if aliases is None:
                aliases = _name_aliases(creator)
                self.alias_cache[cid] = aliases
            local_hits: Counter[str] = _match_roles_in_text(
                creator, own_text, is_manuscript=is_ms, aliases=aliases
            )
            for pid in pids:
                pkey = (pid, cid, is_ms)
                phits = self.parent_hit_cache.get(pkey)
                if phits is None:
                    ptext = get_parent_text(pid)
                    phits = (
                        _match_roles_in_text(creator, ptext, is_manuscript=is_ms, aliases=aliases)
                        if ptext
                        else Counter()
                    )
                    self.parent_hit_cache[pkey] = phits
                local_hits.update(phits)
            if local_hits:
                self.creator_hits[cid].update(local_hits)
                picked_local = _pick_best_role(local_hits)
                if picked_local:
                    self.obj_creator_roles[(oid, cid)] = picked_local

    def finalize(self) -> WaltersRoleIndex:
        creator_roles: dict[str, str] = {}
        for cid, creator in self.creator_map.items():
            bare, _, _ = _split_attribution_and_evidence(creator.name)
            if bare in CULTURE_ANONYMOUS_NAMES:
                continue
            is_ms = self.creator_is_ms.get(cid, False)
            struct = _structural_creator_role(creator, is_manuscript=is_ms)
            if struct is not None:
                creator_roles[cid] = struct
                continue
            picked = _pick_best_role(self.creator_hits.get(cid, Counter()))
            if picked is not None:
                creator_roles[cid] = picked
        pruned_obj_roles = {
            key: role
            for key, role in self.obj_creator_roles.items()
            if role != creator_roles.get(key[1])
        }
        return WaltersRoleIndex(creator_roles=creator_roles, object_creator_roles=pruned_obj_roles)


def build_walters_role_index(
    creator_map: Mapping[str, WaltersCreator],
    art_rows: Iterable[Mapping[str, Any]] = (),
    relationships: Iterable[Mapping[str, Any]] = (),
) -> WaltersRoleIndex:
    """Build deterministic creator and (object_id, creator_id) role tables from official CSVs."""
    parent_map = load_parent_book_map_from_rows(relationships)
    art_by_id: dict[str, Mapping[str, Any]] = {}
    for row in art_rows:
        oid = str(row.get("ObjectID") or "").strip()
        if oid:
            art_by_id[oid] = row

    cleaned_text_cache: dict[str, str] = {}

    def _get_text(obj_id: str) -> str:
        if obj_id not in cleaned_text_cache:
            row = art_by_id.get(obj_id)
            if row is None:
                cleaned_text_cache[obj_id] = ""
            else:
                title = str(row.get("Title") or "").strip()
                desc = _strip_official_html(str(row.get("Description") or ""))
                cleaned_text_cache[obj_id] = f"{title}. {desc}".strip(". ")
        return cleaned_text_cache[obj_id]

    acc = _RoleIndexAccumulator(creator_map)
    for oid, row in art_by_id.items():
        acc.process_row(
            oid=oid,
            raw_creators=str(row.get("Creators") or "").strip(),
            cls=str(row.get("Classification") or "").strip(),
            oname=str(row.get("ObjectName") or "").strip(),
            own_text=_get_text(oid),
            parent_ids=(pid for pid in parent_map.get(oid, ()) if pid in art_by_id),
            get_parent_text=_get_text,
        )
    return acc.finalize()


def build_walters_role_index_from_files(
    creator_map: Mapping[str, WaltersCreator],
    art_csv: Path,
    relationships_csv: Path | None = None,
) -> WaltersRoleIndex:
    """Stream ``art.csv`` and ``relationships.csv`` with minimal memory to build ``WaltersRoleIndex``."""
    csv.field_size_limit(10_000_000)
    parent_map = (
        load_parent_book_map(relationships_csv)
        if relationships_csv is not None and relationships_csv.is_file()
        else {}
    )
    needed_parents = {pid for pids in parent_map.values() for pid in pids}
    parent_texts: dict[str, str] = {}

    if needed_parents:
        with art_csv.open(encoding="utf-8", errors="replace", newline="") as fh:
            for row in csv.DictReader(fh):
                oid = str(row.get("ObjectID") or "").strip()
                if oid in needed_parents:
                    title = str(row.get("Title") or "").strip()
                    desc = _strip_official_html(str(row.get("Description") or ""))
                    parent_texts[oid] = f"{title}. {desc}".strip(". ")

    acc = _RoleIndexAccumulator(creator_map)
    with art_csv.open(encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            oid = str(row.get("ObjectID") or "").strip()
            raw_creators = str(row.get("Creators") or "").strip()
            if not oid or not raw_creators or not CREATOR_ID_PATTERN.match(raw_creators):
                continue
            title = str(row.get("Title") or "").strip()
            desc = _strip_official_html(str(row.get("Description") or ""))
            own_text = f"{title}. {desc}".strip(". ")
            acc.process_row(
                oid=oid,
                raw_creators=raw_creators,
                cls=str(row.get("Classification") or "").strip(),
                oname=str(row.get("ObjectName") or "").strip(),
                own_text=own_text,
                parent_ids=parent_map.get(oid, ()),
                get_parent_text=lambda pid: parent_texts.get(pid, ""),
            )
    return acc.finalize()


def get_cached_walters_role_index(
    art_csv: Path,
    creators_csv: Path,
    relationships_csv: Path | None = None,
) -> WaltersRoleIndex | None:
    """Return a module-cached ``WaltersRoleIndex`` keyed by file paths and mtimes."""
    art_key = _file_cache_key(art_csv)
    creators_key = _file_cache_key(creators_csv)
    if art_key is None or creators_key is None:
        return None
    rel_key = _file_cache_key(relationships_csv) if relationships_csv is not None else None
    cache_key = (art_key, creators_key, rel_key)
    cached = _ROLE_INDEX_CACHE.get(cache_key)
    if cached is not None:
        return cached
    creator_map = get_cached_walters_creator_map(creators_csv)
    if creator_map is None:
        return None
    built = build_walters_role_index_from_files(creator_map, art_csv, relationships_csv)
    _ROLE_INDEX_CACHE[cache_key] = built
    return built


def resolve_walters_creators(
    raw_value: str,
    creator_map: Mapping[str, WaltersCreator],
    *,
    role_index: WaltersRoleIndex | None = None,
    object_id: str = "",
    classification: str = "",
    object_name: str = "",
    title: str = "",
    description: str = "",
    parent_descriptions: Iterable[str] = (),
) -> WaltersResolution:
    """Resolve raw Walters ``Creators`` / numeric ``artist_name`` into structured producers and display line."""
    raw = str(raw_value or "").strip()
    if not raw or raw == "Unknown Artist":
        return WaltersResolution(raw, (), "unknown", "Unknown Artist", (), (), (), (), (), ())

    if not CREATOR_ID_PATTERN.match(raw):
        bare, qualifier, evidence = _split_attribution_and_evidence(raw)
        if bare in CULTURE_ANONYMOUS_NAMES:
            cultures = () if bare in _NON_CULTURE_PLACEHOLDERS else (bare,)
            status = "culture_only" if cultures else "unknown"
            return WaltersResolution(
                raw_value=raw,
                creator_ids=(),
                status=status,
                artist_name="Unknown Artist",
                producers=(),
                visual_producers=(),
                culture_attributions=cultures,
                attribution_qualifiers=(qualifier,) if qualifier else (),
                attribution_evidence=(evidence,) if evidence else (),
                unresolved_ids=(),
            )
        display = f"{ATTRIBUTION_PREFIXES[qualifier]} {bare}" if qualifier else bare
        prod = WaltersProducer(
            creator_id=None,
            name=bare,
            display_name=display,
            role="unspecified",
            attribution_qualifier=qualifier,
        )
        return WaltersResolution(
            raw_value=raw,
            creator_ids=(),
            status="named_visual",
            artist_name=display,
            producers=(prod,),
            visual_producers=(prod,),
            culture_attributions=(),
            attribution_qualifiers=(qualifier,) if qualifier else (),
            attribution_evidence=(evidence,) if evidence else (),
            unresolved_ids=(),
        )

    seen_ids: list[str] = []
    for part in re.split(r"[|;,]", raw):
        cid = part.strip()
        if cid and cid not in seen_ids:
            seen_ids.append(cid)

    producers: list[WaltersProducer] = []
    visual_producers: list[WaltersProducer] = []
    cultures: list[str] = []
    qualifiers: list[str] = []
    evidences: list[str] = []
    unresolved: list[str] = []
    seen_producer_keys: set[tuple[str, str, str | None]] = set()

    for cid in seen_ids:
        rec = creator_map.get(cid)
        if rec is None or not rec.name:
            unresolved.append(cid)
            continue
        cleaned = clean_creator_name(rec.name)
        if cleaned in CULTURE_ANONYMOUS_NAMES:
            if cleaned not in _NON_CULTURE_PLACEHOLDERS and cleaned not in cultures:
                cultures.append(cleaned)
            continue

        bare, qualifier, evidence = _split_attribution_and_evidence(cleaned)
        if bare in CULTURE_ANONYMOUS_NAMES:
            if bare not in _NON_CULTURE_PLACEHOLDERS and bare not in cultures:
                cultures.append(bare)
            continue

        role: str | None = None
        if role_index is not None:
            if object_id:
                role = role_index.object_creator_roles.get((object_id, cid))
            if role is None:
                role = role_index.creator_roles.get(cid)
        if role is None:
            role = infer_role_from_object_metadata(
                rec,
                classification=classification,
                object_name=object_name,
                title=title,
                description=description,
                parent_descriptions=parent_descriptions,
            )
        if role not in VALID_PRODUCER_ROLES:
            role = "unspecified"

        if qualifier and qualifier not in qualifiers:
            qualifiers.append(qualifier)
        if evidence and evidence not in evidences:
            evidences.append(evidence)

        display_name = f"{ATTRIBUTION_PREFIXES[qualifier]} {bare}" if qualifier else bare
        pkey = (role, bare, cid)
        if pkey in seen_producer_keys:
            continue
        seen_producer_keys.add(pkey)

        prod = WaltersProducer(
            creator_id=cid,
            name=bare,
            display_name=display_name,
            role=role,
            attribution_qualifier=qualifier,
            creator_url=rec.creator_url,
        )
        producers.append(prod)
        if _shows_as_artist(role, text_object=_is_text_object(classification, object_name)):
            visual_producers.append(prod)

    if visual_producers:
        display_names = list(dict.fromkeys(p.display_name for p in visual_producers))
        return WaltersResolution(
            raw_value=raw,
            creator_ids=tuple(seen_ids),
            status="named_visual",
            artist_name="; ".join(display_names),
            producers=tuple(producers),
            visual_producers=tuple(visual_producers),
            culture_attributions=tuple(cultures),
            attribution_qualifiers=tuple(qualifiers),
            attribution_evidence=tuple(evidences),
            unresolved_ids=tuple(unresolved),
        )

    if producers:
        return WaltersResolution(
            raw_value=raw,
            creator_ids=tuple(seen_ids),
            status="author_only_manuscript",
            artist_name="Unknown Artist",
            producers=tuple(producers),
            visual_producers=(),
            culture_attributions=tuple(cultures),
            attribution_qualifiers=tuple(qualifiers),
            attribution_evidence=tuple(evidences),
            unresolved_ids=tuple(unresolved),
        )

    if cultures:
        return WaltersResolution(
            raw_value=raw,
            creator_ids=tuple(seen_ids),
            status="culture_only",
            artist_name="Unknown Artist",
            producers=(),
            visual_producers=(),
            culture_attributions=tuple(cultures),
            attribution_qualifiers=tuple(qualifiers),
            attribution_evidence=tuple(evidences),
            unresolved_ids=tuple(unresolved),
        )

    if unresolved:
        return WaltersResolution(
            raw_value=raw,
            creator_ids=tuple(seen_ids),
            status="unresolvable",
            artist_name="Unknown Artist",
            producers=(),
            visual_producers=(),
            culture_attributions=(),
            attribution_qualifiers=(),
            attribution_evidence=(),
            unresolved_ids=tuple(unresolved),
        )

    return WaltersResolution(
        raw_value=raw,
        creator_ids=tuple(seen_ids),
        status="unknown",
        artist_name="Unknown Artist",
        producers=(),
        visual_producers=(),
        culture_attributions=(),
        attribution_qualifiers=(),
        attribution_evidence=(),
        unresolved_ids=(),
    )
