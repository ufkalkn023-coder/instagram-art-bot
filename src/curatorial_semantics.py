"""Semantic constraints that a topic title commits to, checked against museum metadata.

``curatorial_relevance`` decides whether an artwork names a topic's subject. That is
not enough: "Socrates in Neoclassical Art" also commits to a period, "Fish in Still
Life" to a genre, "Cathedral Interiors in Paint" to a space and a medium, and
"Narcissus at the Pool" to the myth rather than the flower. This module turns those
commitments into explicit, explainable constraints and checks each artwork:

* **facets**: work type, period, genre, and space. Each work is ``satisfied``,
  ``contradicted``, or ``unknown`` for every required facet. A contradiction rejects
  the work; an unknown never silently counts as a pass (the gate asks for review).
* **sense**: words that name different things (a myth and a flower, two biblical
  episodes) are resolved with a small lexicon of cue words, not per-topic rules.
* **lead subject**: in narrative and place topics, a work that only matches a
  secondary theme word (``philosopher`` in a Socrates topic, ``canal`` in an
  Amsterdam topic) is at most secondary.
* **title promises**: depictable motifs in the title (``Candlelight``, ``Dawn``,
  ``Trees``) must be visible in a meaningful share of the carousel.

Everything here is deterministic, reads only metadata, and records why it decided.
The vocabularies are data, kept short and general: they describe kinds of meaning
(genres, periods, spaces, media), not individual topics.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.editorial_memory import normalize_text
from src.text_folding import fold_diacritics

SATISFIED = "satisfied"
CONTRADICTED = "contradicted"
UNKNOWN = "unknown"

# Categories whose topics are about one named figure, event, idea, or place.
LEAD_SUBJECT_CATEGORIES: frozenset[str] = frozenset(
    {"religion_sacred", "philosophy_ideas", "historical_event", "geography_city", "shared_motif"}
)

# --- Facet vocabularies ------------------------------------------------------

# Period words mapped to the date span in which works can belong to them. A small
# tolerance is applied when checking, so borderline dates are not over-rejected.
PERIOD_SPANS: dict[str, tuple[int, int]] = {
    "neoclassical": (1750, 1850),
    "neoclassicism": (1750, 1850),
    "baroque": (1590, 1750),
    "rococo": (1715, 1790),
    "renaissance": (1400, 1620),
    "mannerism": (1520, 1610),
    "mannerist": (1520, 1610),
    "romantic": (1780, 1860),
    "romanticism": (1780, 1860),
    "impressionism": (1860, 1910),
    "impressionist": (1860, 1910),
    "post-impressionism": (1880, 1915),
    "pre-raphaelite": (1848, 1920),
    "realism": (1840, 1900),
    "realist": (1840, 1900),
    "symbolism": (1870, 1915),
    "symbolist": (1870, 1915),
    "medieval": (500, 1500),
    "old master": (1300, 1800),
    "old masters": (1300, 1800),
    "belle epoque": (1871, 1914),
    "golden age": (1580, 1710),
    "byzantine": (330, 1453),
    "romanesque": (950, 1200),
    "gothic": (1140, 1550),
    "neo-classical": (1750, 1850),
    "art nouveau": (1890, 1914),
}
PERIOD_TOLERANCE_YEARS = 10

# Spellings of one period, and umbrella terms that contain several periods (a label naming
# an umbrella neither confirms nor contradicts a specific period).
_PERIOD_FAMILY: dict[str, str] = {
    "neoclassicism": "neoclassical", "neo-classical": "neoclassical", "romanticism": "romantic",
    "impressionist": "impressionism", "realist": "realism", "symbolist": "symbolism",
    "mannerist": "mannerism", "old masters": "old master",
}
_UMBRELLA_PERIODS: frozenset[str] = frozenset({"old master", "golden age", "medieval"})


def _period_family(term: str) -> str:
    return _PERIOD_FAMILY.get(term, term)

# Work types a title can require, and the metadata words that reveal each one.
WORK_TYPE_WORDS: dict[str, str] = {
    "painting": "painting", "paintings": "painting", "paint": "painting", "painted": "painting",
    "oil": "painting", "oils": "painting", "canvas": "painting", "canvases": "painting",
    "scroll": "painting", "scrolls": "painting",
    "drawing": "drawing", "drawings": "drawing", "sketch": "drawing", "sketches": "drawing",
    "print": "print", "prints": "print", "etching": "print", "etchings": "print",
    "woodblock": "print", "woodcut": "print", "woodcuts": "print", "engraving": "print",
    "engravings": "print", "lithograph": "print", "lithographs": "print", "poster": "print",
    "posters": "print",
    "sculpture": "sculpture", "sculptures": "sculpture", "statue": "sculpture",
    "photograph": "photograph", "photographs": "photograph", "photography": "photograph",
}
# Media a title can name ("in Watercolor and Oil"). Museums file a watercolour as a drawing
# or a painting by department, so the work's lead technique decides, not its classification.
MEDIUM_WORDS: dict[str, str] = {
    "watercolor": "watercolor", "watercolors": "watercolor", "watercolour": "watercolor",
    "watercolours": "watercolor", "gouache": "gouache", "pastel": "pastel", "pastels": "pastel",
}
_MEDIUM_EVIDENCE: dict[str, re.Pattern[str]] = {
    "watercolor": re.compile(r"\bwatercolou?rs?\b"),
    "gouache": re.compile(r"\bgouaches?\b"),
    "pastel": re.compile(r"\bpastels?\b"),
}
# The lead technique is the first statement before "with" or "over", a comma or a semicolon:
# "Watercolor over graphite" is a watercolour, "Graphite with touches of watercolor" is not.
_LEAD_TECHNIQUE_SPLIT_RE = re.compile(r"\s+(?:with|over)\s+|[,;(]")


def lead_medium(artwork: Mapping[str, Any]) -> str | None:
    """The medium named by a work's lead technique, or None when it names none of MEDIUM_WORDS."""
    raw = artwork.get("medium") or artwork.get("artistic_technique_json") or ""
    if not isinstance(raw, str) and isinstance(raw, Iterable):
        raw = "; ".join(str(v) for v in raw)
    technique = fold_diacritics(raw).lower().strip(' []"')  # punctuation kept: it ends the lead
    lead = next((p for p in _LEAD_TECHNIQUE_SPLIT_RE.split(technique) if p.strip()), "")
    return next((m for m, pattern in _MEDIUM_EVIDENCE.items() if pattern.search(lead)), None)


_WORK_TYPE_EVIDENCE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("print", re.compile(r"\b(etching|engraving|lithograph|woodcut|woodblock|drypoint|mezzotint|aquatint|"
                         r"print|poster|chromolithograph|screenprint)s?\b")),
    ("photograph", re.compile(r"\b(photograph|albumen|gelatin silver|daguerreotype)s?\b")),
    ("sculpture", re.compile(r"\b(sculpture|statue|bronze figure|marble bust|relief)s?\b")),
    ("drawing", re.compile(r"\b(drawing|graphite|chalk|charcoal|pen and (brown |black |gray |grey )?ink|"
                           r"red chalk|black chalk|silverpoint|pastel|sketch)s?\b")),
    ("painting", re.compile(r"\b(painting|oil|tempera|gouache|watercolou?r|fresco|on canvas|on panel|"
                            r"on wood|on copper|on slate|hanging scroll|handscroll|album leaf|ink and color|"
                            r"ink on silk|on silk|nikuhitsu)s?\b")),
)

# Genres: positive evidence and the scene cues that contradict them.
GENRES: dict[str, dict[str, tuple[str, ...]]] = {
    "still_life": {
        "title_phrases": ("still life", "still lifes", "still-life", "still-lifes"),
        "evidence": ("still life", "still-life", "nature morte", "vanitas", "stilleven", "breakfast piece",
                     "banquet piece", "flower piece"),
        "contradiction": ("woman", "women", "man ", "men", "girl", "boy", "couple", "lady", "gentleman",
                          "portrait", "fishing", "fisherman", "fishermen", "market", "baker", "landscape",
                          "view of", "harbor", "harbour", "beach", "shore", "boats", "gate", "street", "town",
                          "interior with", "self-portrait", "seated", "standing", "selling", "seller",
                          "vendor", "fishmonger", "player", "musician", "drinker", "smoker", "peasant",
                          "peasants", "soldier", "soldiers", "family", "merry company", "tavern", "feast"),
    },
    "portrait": {
        "title_phrases": ("portraits", "portraiture"),
        "evidence": ("portrait", "self-portrait", "bust of", "head of"),
        "contradiction": ("landscape", "still life", "view of"),
    },
    "landscape": {
        "title_phrases": ("landscapes", "landscape painting"),
        "evidence": ("landscape", "landscapes", "view of", "valley", "river", "forest", "woods", "trees",
                     "field", "mountain", "pond", "lake"),
        "contradiction": ("portrait", "still life", "interior"),
    },
}

# Space words that can follow a subject in a title ("Cathedral Interiors").
SPACE_WORDS: dict[str, str] = {"interior": "interior", "interiors": "interior", "inside": "interior",
                               "exterior": "exterior", "exteriors": "exterior", "facade": "exterior",
                               "facades": "exterior"}
SPACE_EVIDENCE: dict[str, tuple[str, ...]] = {
    "interior": ("interior", "inside", "nave", "transept", "choir", "aisle", "crypt", "chancel", "vault",
                 "chapel of", "ambulatory", "apse", "cloister"),
    "exterior": ("facade", "façade", "exterior", " from ", "view of", "seen from", "tower", "spire",
                 "campanile", "west front", "portal", "sunrise", "sunset", "moonlight", "in the snow",
                 "square", "close"),
}

# Depictable motifs a title can promise, with metadata words that show them.
# Only concrete, visible things belong here; ideas and moods never become promises.
MOTIF_SYNONYMS: dict[str, tuple[str, ...]] = {
    "candlelight": ("candle", "candles", "candlelight", "candlelit", "flame", "lamp", "smoking flame",
                    "night light", "by night"),
    "candle": ("candle", "candles", "candlelight", "candlelit", "flame", "lamp"),
    "lantern": ("lantern", "lanterns", "lamp"),
    "flame": ("flame", "flames", "candle", "fire", "lamp"),
    "fire": ("fire", "fires", "flame", "flames", "hearth", "burning", "blaze"),
    "dawn": ("dawn", "sunrise", "morning", "daybreak", "early light", "matin", "aurora"),
    "dusk": ("dusk", "sunset", "evening", "twilight", "crepuscule"),
    "night": ("night", "nocturne", "moonlight", "moonlit", "evening"),
    "moon": ("moon", "moonlight", "moonlit", "lunar"),
    "tree": ("tree", "trees", "wood", "woods", "forest", "willow", "willows", "oak", "oaks", "birch",
             "poplar", "poplars", "elm", "pine", "grove", "orchard"),
    "mirror": ("mirror", "mirrors", "looking glass", "reflection"),
    "window": ("window", "windows", "casement"),
    "mist": ("mist", "misty", "fog", "foggy", "haze"),
    "snow": ("snow", "snowy", "winter", "frost"),
    "rain": ("rain", "rainy", "shower", "storm"),
    "river": ("river", "stream", "brook", "riverbank"),
    "sea": ("sea", "seascape", "ocean", "marine", "waves", "coast"),
    "garden": ("garden", "gardens", "park"),
    "skull": ("skull", "skulls", "vanitas"),
    "book": ("book", "books", "reading", "letter"),
    "music": ("music", "musician", "lute", "violin", "guitar", "flute", "harp", "lyre", "singer"),
    "horse": ("horse", "horses", "rider", "cavalry"),
    "ship": ("ship", "ships", "boat", "boats", "sail", "vessel", "harbor", "harbour"),
    "bridge": ("bridge", "bridges"),
    "chair": ("chair", "chairs", "armchair", "seat", "bench"),
    "bread": ("bread", "loaf", "loaves", "roll", "rolls"),
    "cheese": ("cheese", "cheeses"),
    "glass": ("glass", "glasses", "roemer", "goblet", "wine glass", "beaker"),
    "wine": ("wine", "roemer", "goblet", "grapes"),
    "table": ("table", "tabletop", "ledge"),
    "cloud": ("cloud", "clouds", "sky"),
    "gold": ("gold", "golden", "gilded", "gilt"),
    "water": ("water", "pool", "pond", "river", "lake", "fountain", "spring", "sea"),
    "pool": ("pool", "pond", "fountain", "spring", "water"),
}

# --- Sense lexicon -----------------------------------------------------------
# Subjects that name different things. A topic's sense comes from its own text;
# a work whose metadata cues only another sense is a homonym, not a match.
SENSE_LEXICON: dict[str, dict[str, Any]] = {
    "narcissus": {
        "default": "myth",
        "senses": {
            "myth": {"cues": ("pool", "spring", "fountain", "echo", "reflection", "reflected", "youth", "ovid",
                              "metamorphos", "nymph", "mythology", "mythological", "self-love", "gazing")},
            "flower": {"binomial": True, "cues": ("rock", "rocks", "bamboo", "plum", "orchid", "vase", "bulb", "daffodil",
                                "blossom", "narcissi", "flowers", "flower", "bouquet", "botanical", "album",
                                "bare trees", "ming", "qing", "china", "chinese", "japan", "japanese", "korea"),
                       "cultures": ("china", "chinese", "japan", "japanese", "korea", "korean")},
        },
    },
    "annunciation": {
        "default": "virgin",
        "senses": {
            "virgin": {"cues": ("virgin", "mary", "gabriel", "ave", "lily", "dove")},
            "shepherds": {"phrases": ("annunciation to the shepherds", "announcement to the shepherds",
                                      "angel appearing to the shepherds"), "cues": ("shepherds", "sheep", "flock")},
            "joachim": {"phrases": ("annunciation to joachim", "annunciation to saint joachim")},
            "anna": {"phrases": ("annunciation to anna", "annunciation to saint anne", "annunciation to anne")},
            "zacharias": {"phrases": ("annunciation to zacharias", "annunciation to zechariah")},
            "death": {"phrases": ("annunciation of the death", "annunciation of the virgin's death")},
        },
    },
    "adoration": {
        "default": "magi",
        "senses": {
            "magi": {"phrases": ("adoration of the magi", "adoration of the kings"), "cues": ("magi", "kings")},
            "shepherds": {"phrases": ("adoration of the shepherds",), "cues": ("shepherds",)},
            "lamb": {"phrases": ("adoration of the lamb", "adoration of the mystic lamb")},
            "child": {"phrases": ("adoration of the child", "virgin adoring the child")},
        },
    },
    "orpheus": {
        # Episodes of one story: another episode is still the figure, so it is demoted, not rejected.
        "kind": "episode",
        "default": "loss",
        "senses": {
            "loss": {"cues": ("eurydice", "underworld", "hades", "looking back", "look back", "lament",
                              "loss", "memory", "death of eurydice", "pluto")},
            "charming": {"cues": ("charming", "beasts", "animals", "playing to the animals", "enchanting")},
            "death": {"cues": ("maenads", "bacchantes", "head of orpheus", "death of orpheus", "thracian")},
        },
    },
    "flora": {
        "default": "goddess",
        "senses": {
            "goddess": {"cues": ("goddess", "spring", "zephyr", "nymph", "mythology")},
            "botany": {"cues": ("botanical", "species", "herbarium", "plate", "plants of", "flora of")},
        },
    },
    "diana": {
        "default": "goddess",
        "senses": {
            "goddess": {"cues": ("goddess", "hunt", "huntress", "actaeon", "nymphs", "callisto", "endymion",
                                 "bath", "bathing")},
            "sitter": {"cues": ("portrait of", "lady diana", "mrs", "miss", "duchess", "countess")},
        },
    },
    "temptation": {
        "default": "anthony",
        "senses": {
            "anthony": {"cues": ("anthony", "antony", "hermit", "demons")},
            "christ": {"cues": ("christ", "wilderness", "satan")},
            "eve": {"cues": ("adam", "eve", "serpent", "apple", "fall of man")},
        },
    },
    "baptism": {
        "default": "christ",
        "senses": {
            "christ": {"cues": ("christ", "jordan", "john the baptist", "baptist")},
            "other": {"cues": ("eunuch", "constantine", "clovis", "neophytes", "hermogenes")},
        },
    },
}

_WORD_RE = re.compile(r"[a-z][a-z'\-]*[a-z]|[a-z]")


def _norm(text: Any) -> str:
    return " " + normalize_text(str(text or "")).replace("é", "e") + " "


def _contains_phrase(text: str, phrase: str) -> bool:
    phrase = normalize_text(phrase)
    if phrase.startswith(" ") or phrase.endswith(" "):
        return phrase in text
    return re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text) is not None


@dataclass(frozen=True)
class Constraint:
    facet: str           # work_type | period | genre | space
    values: tuple[str, ...]
    source: str          # where the title commits to it, e.g. "title qualifier 'in Neoclassical Art'"
    span: tuple[int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"facet": self.facet, "values": list(self.values), "source": self.source}
        if self.span:
            out["span"] = list(self.span)
        return out


@dataclass(frozen=True)
class SemanticProfile:
    constraints: tuple[Constraint, ...] = ()
    lead_subject: str | None = None
    # Places listed with the lead in the title head ("Delhi and Agra"): each one is a lead.
    co_leads: tuple[str, ...] = ()
    lead_enforced: bool = False
    senses: Mapping[str, str] = field(default_factory=dict)  # subject -> topic sense
    promises: tuple[str, ...] = ()
    comparison_sides: tuple[str, ...] = ()
    comparative: bool = False
    # Stems of capitalised words in the curator's queries: named people, places, events.
    named_terms: frozenset[str] = frozenset()
    # What the title promises about its subject ("Along the Canals", "by Candlelight", the
    # motifs of an artist topic): a primary work must show at least one of them.
    required_promises: tuple[str, ...] = ()
    # Metadata words that show each motif promise, minus the topic's own subject words
    # ("vanitas" cannot show the "skull" a vanitas topic promises).
    promise_cues: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "constraints": [c.to_dict() for c in self.constraints],
            "lead_subject": self.lead_subject,
            "co_leads": list(self.co_leads),
            "lead_enforced": self.lead_enforced,
            "senses": dict(self.senses),
            "promises": list(self.promises),
            "comparative": self.comparative,
            "comparison_sides": list(self.comparison_sides),
            "required_promises": list(self.required_promises),
        }


# --- Topic side ---------------------------------------------------------------

_QUALIFIER_RE = re.compile(r"\s+(?:in|across|through)\s+(?P<q>[A-Z0-9][^:]*)$")


_PLACE_TAIL_RE = re.compile(r"\b(?:of|in)\s+(?P<place>[A-Z][A-Za-z]+)\s*$")


def _title_place(title: str, category: str = "") -> str | None:
    """'Ruins and Skies of Italy' -> 'italian': a country or city the title promises.

    A single nationality adjective in the title ("Early Russian Modernism") is the same
    promise, except in topics that compare cultures.
    """
    if category not in {"cross_cultural_dialogue", "comparative_art"}:
        words = set(_WORD_RE.findall(normalize_text(title)))
        sides = [side for side, cues in _SIDE_CUES.items() if side != "european" and side in words]
        if len(sides) == 1:
            return sides[0]
    for clause in title.split(":"):
        m = _PLACE_TAIL_RE.search(clause.strip())
        if not m:
            continue
        word = normalize_text(m.group("place"))
        for side, cues in _SIDE_CUES.items():
            if side != "european" and word in cues:
                return side
    return None


def _query_named(criteria: Mapping[str, Any]) -> frozenset[str]:
    from src.curatorial_relevance import stem

    return frozenset(stem(w.lower()) for q in (criteria.get("search_queries") or ())
                     for w in re.findall(r"\b[A-Z][a-z'\-]+", str(q)))


def _coordinated_places(
    title: str, qualifier: str, lead: str | None, anchors: Sequence[str], named: frozenset[str]
) -> tuple[str, ...]:
    """Named places listed with the lead in the title head: 'Delhi and Agra in Mughal Art' -> ('agra',).

    Only bare list items count: an item with a preposition ("Cliffs Along the Rhine")
    attaches a setting, which stays a promise.
    """
    from src.curatorial_relevance import _same_term, stem

    if not lead or lead not in named:
        return ()
    head = title.split(":", 1)[0]
    if qualifier:
        head = head.replace(qualifier, " ")
    head = re.sub(r"\s+(?:in|across|through)\s*$", " ", head.strip())
    items = [normalize_text(i) for i in re.split(r",|&|\band\b", head, flags=re.IGNORECASE)]
    items = [i for i in items if i]
    if len(items) < 2:
        return ()
    found = []
    for item in items:
        raw_words = _WORD_RE.findall(item)
        if any(w in _PROMISE_PREPOSITIONS for w in raw_words):
            found.append([])
            continue
        words = [stem(w) for w in raw_words]
        found.append([a for a in anchors if a in named and any(w == a or _same_term(w, a) for w in words)])
    if not any(lead in f for f in found):
        return ()
    return tuple(dict.fromkeys(a for f in found if lead not in f for a in f))


def _title_qualifier(title: str) -> str:
    """The trailing 'in X' of the title's main clause: what the works must be, not what they show."""
    head = title.split(":", 1)[0].strip()
    head = re.sub(r"\s*\([^)]*\)\s*$", "", head)
    m = _QUALIFIER_RE.search(head)
    if m:
        return m.group("q").strip()
    # "Mary Magdalene: Contemplation by Candlelight" has no qualifier; "Belle Epoque
    # Paris in Posters and Paint" does. A subtitle may also carry one.
    if ":" in title:
        tail = title.split(":", 1)[1].strip()
        m = _QUALIFIER_RE.search(tail)
        if m and any(w in normalize_text(m.group("q")) for w in (*WORK_TYPE_WORDS, *PERIOD_SPANS)):
            return m.group("q").strip()
    return ""


def _period_constraint(text: str, source: str) -> Constraint | None:
    norm = _norm(text)
    for word in sorted(PERIOD_SPANS, key=len, reverse=True):
        if _contains_phrase(norm, word):
            return Constraint("period", (word,), source, PERIOD_SPANS[word])
    return None


def _explicit_year_span(title: str) -> tuple[int, int] | None:
    m = re.search(r"\((\d{4})\s*[-–]\s*(\d{4})\)", title)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def _work_type_constraint(text: str, source: str) -> Constraint | None:
    types = []
    for tok in _WORD_RE.findall(normalize_text(text)):
        wt = WORK_TYPE_WORDS.get(tok) or MEDIUM_WORDS.get(tok)
        if wt and wt not in types:
            types.append(wt)
    return Constraint("work_type", tuple(types), source) if types else None


def _topic_sense(subject: str, topic_text: str) -> str:
    entry = SENSE_LEXICON[subject]
    best, best_score = entry["default"], 0
    for name, sense in entry["senses"].items():
        score = sum(2 for p in sense.get("phrases", ()) if _contains_phrase(topic_text, p))
        score += sum(1 for c in sense.get("cues", ()) if _contains_phrase(topic_text, c))
        if score > best_score:
            best, best_score = name, score
    return best


# Words that attach a setting, scene or circumstance to the title's subject.
# "of" is left out: it usually forms one name with the subject ("Siege of Paris").
_PROMISE_PREPOSITIONS: frozenset[str] = frozenset(
    """along at by beside near on under over among amid beneath below within inside outside
    behind around in into with from through across upon against""".split()
)


def _required_promises(
    title: str, lead: str | None, candidates: Sequence[str], *, structural_subject: bool, motif_keys: Sequence[str]
) -> tuple[str, ...]:
    """Candidates the title commits to about its subject, not alternatives to it.

    A candidate in a list with the subject ("Bread, Cheese, and Glass") is another
    subject. One attached by a preposition ("Amsterdam Along the Canals", "by
    Candlelight") or named in a subtitle about the subject ("Saint Jerome: Study by
    Candlelight") is a promise. When the artist or date is the subject, every motif
    the title names is a promise.
    """
    from src.curatorial_relevance import _same_term, stem

    if structural_subject:
        return tuple(k for k in motif_keys)
    if not lead:
        return ()
    clauses = [[stem(w) for w in _WORD_RE.findall(normalize_text(c))] for c in title.split(":")]

    def _positions(term: str) -> list[tuple[int, int]]:
        return [(ci, wi) for ci, words in enumerate(clauses) for wi, w in enumerate(words)
                if w == term or _same_term(w, term)]

    lead_pos = _positions(lead)
    if not lead_pos:
        return ()
    lead_clause, lead_idx = lead_pos[0]
    out: list[str] = []
    for term in candidates:
        if term == lead or term in out:
            continue
        for ci, wi in _positions(term):
            if ci != lead_clause:
                out.append(term)
                break
            lo, hi = sorted((lead_idx, wi))
            if any(w in _PROMISE_PREPOSITIONS for w in clauses[ci][lo + 1:hi]):
                out.append(term)
                break
    return tuple(out)


def build_semantic_profile(topic: Mapping[str, Any], relevance_profile: Any) -> SemanticProfile:
    """Derive the title's commitments. ``relevance_profile`` is a ``TopicProfile``."""
    title = str(topic.get("title_en") or "").strip()
    category = str(topic.get("category") or "").strip().lower()
    criteria = topic.get("selection_criteria") or {}
    queries = " ".join(str(q) for q in (criteria.get("search_queries") or ()))
    norm_title = _norm(title)
    constraints: list[Constraint] = []

    qualifier = _title_qualifier(title)
    if qualifier:
        src = f"title qualifier 'in {qualifier}'"
        wt = _work_type_constraint(qualifier, src)
        if wt:
            constraints.append(wt)
        if not (criteria.get("year_range") or criteria.get("exact_year")):
            per = _period_constraint(qualifier, src)
            if per:
                constraints.append(per)
    place = None if re.search(r"\b(vs\.?|versus|compared)\b", title, re.I) else _title_place(title, category)
    if place:
        constraints.append(Constraint("place", _SIDE_CUES[place], f"title names the place '{place}'"))
    comparative = bool(re.search(r"\b(vs\.?|versus|compared|across cultures|different cultures)\b", title, re.I))
    if category == "art_movement" and not any(c.facet == "period" for c in constraints):
        per = _period_constraint(title + " " + queries, "art movement topic")
        if per:
            constraints.append(per)
    span = _explicit_year_span(title)
    if span and not (criteria.get("year_range") or criteria.get("exact_year")):
        constraints.append(Constraint("period", (f"{span[0]}-{span[1]}",), "dates in title", span))

    # A period word right before a subject word ("Gothic Cathedral Interiors") names the
    # style of what is depicted, not when the work was made.
    if category != "art_movement":
        head_words = _WORD_RE.findall(normalize_text(title.replace(qualifier, " ") if qualifier else title))
        from src.curatorial_relevance import _same_term as _same, stem as _stem

        anchor_list = tuple(getattr(relevance_profile, "anchor_terms", ()) or ())
        for i, word in enumerate(head_words[:-1]):
            term = word if word in PERIOD_SPANS else None
            if term is None or any(c.facet == "period" and term in c.values for c in constraints):
                continue
            nxt = _stem(head_words[i + 1])
            if any(nxt == a or _same(nxt, a) for a in anchor_list):
                constraints.append(Constraint("depicted_style", (term,), f"title names '{word} {head_words[i + 1]}'"))

    named_genres = [g for g, spec in GENRES.items()
                    if any(_contains_phrase(norm_title, p) for p in spec["title_phrases"])]
    # "Rembrandt's Portraits": the genre is already the anchor. A title listing several
    # genres ("in Landscapes and Portraits") accepts any of them.
    if named_genres and named_genres != ["portrait"]:
        label = " or ".join(g.replace("_", " ") for g in named_genres)
        constraints.append(Constraint("genre", tuple(named_genres), f"title names the genre '{label}'"))

    anchors = tuple(getattr(relevance_profile, "anchor_terms", ()) or ())
    title_words = [w for w in _WORD_RE.findall(normalize_text(title))]
    for i, word in enumerate(title_words):
        space = SPACE_WORDS.get(word)
        if space and i > 0 and any(title_words[i - 1].startswith(a[:5]) for a in anchors):
            constraints.append(Constraint("space", (space,), f"title names '{title_words[i - 1]} {word}'"))

    # Lead subject: the anchor named first in the title.
    lead = None
    positions = []
    for a in anchors:
        m = re.search(rf"\b{re.escape(a[:6])}", normalize_text(title))
        if m:
            positions.append((m.start(), a))
    if positions:
        lead = min(positions)[1]
        # A compound-only anchor right before a stand-alone one modifies it ("Open Windows"):
        # the noun it modifies is the subject.
        compound_only = frozenset(getattr(relevance_profile, "compound_only_anchors", ()) or ())
        if lead in compound_only:
            from src.curatorial_relevance import _same_term as _same_t, stem as _stem_t

            raw = fold_diacritics(title).lower()
            spans = list(re.finditer(r"[a-z][a-z'\-]*[a-z]|[a-z]", raw))
            words = [_stem_t(m.group()) for m in spans]
            idx = next((i for i, w in enumerate(words) if w == lead or _same_t(w, lead)), None)
            # Only a word right after it, with nothing but a space between ("Fools, Jesters" is a list).
            if idx is not None and idx + 1 < len(words) and not raw[spans[idx].end():spans[idx + 1].start()].strip():
                nxt = words[idx + 1]
                head = next((a for a in anchors if a not in compound_only and (a == nxt or _same_t(a, nxt))), None)
                if head:
                    lead = head
    lead_enforced = bool(
        lead
        and category in LEAD_SUBJECT_CATEGORIES
        and len(anchors) >= 2
        and not getattr(relevance_profile, "artist", None)
    )
    co_leads = (_coordinated_places(title, qualifier, lead, anchors, _query_named(criteria))
                if category == "geography_city" else ())

    topic_text = _norm(" ".join([title, str(topic.get("description_en") or ""), queries, category]))
    senses = {s: _topic_sense(s, topic_text) for s in SENSE_LEXICON if any(a.startswith(s[:6]) for a in anchors)}

    promises: list[str] = []
    for word in title_words:
        key = word if word in MOTIF_SYNONYMS else (word[:-1] if word.endswith("s") and word[:-1] in MOTIF_SYNONYMS else None)
        if key and key not in promises and not any(key.startswith(a[:5]) or a.startswith(key[:5]) for a in anchors if a == lead):
            promises.append(key)
    # A promise that is the topic's only anchor is the subject itself, not an extra promise.
    if len(anchors) == 1:
        promises = [p for p in promises if not anchors[0].startswith(p[:5])]

    sides: list[str] = []
    m = re.search(r"([A-Za-z]+)\s+[A-Za-z]+\s+(?:vs\.?|versus)\s+([A-Za-z]+)", title)
    if m:
        sides = [normalize_text(m.group(1)), normalize_text(m.group(2))]

    from src.curatorial_relevance import stem

    named = frozenset(
        stem(w.lower())
        for q in (criteria.get("search_queries") or ())
        for w in re.findall(r"\b[A-Z][a-z'\-]+", str(q))
    )
    from src.curatorial_relevance import _same_term
    # Work-type words ("in Prints and Paintings") are constraints, never promises; so is a
    # trailing qualifier that says what kind of works these are ("in Night Paintings").
    work_type_stems = {stem(w) for w in WORK_TYPE_WORDS}
    qualifier_words = set()
    if qualifier and _work_type_constraint(qualifier, "") is not None:
        qualifier_words = {stem(w) for w in _WORD_RE.findall(normalize_text(qualifier))}
    anchor_promises = [a for a in anchors if a not in work_type_stems and a != lead and a not in co_leads]
    required = _required_promises(
        title, lead,
        [t for t in [*promises, *anchor_promises]
         if not any(t == q or _same_term(t, q) for q in qualifier_words)],
        structural_subject=bool(getattr(relevance_profile, "structural_is_subject", False)),
        motif_keys=promises,
    )
    def _is_promise_word(anchor: str, key: str) -> bool:
        return _same_term(anchor, key) or anchor.startswith(key[:5]) or key.startswith(anchor[:5])

    # A synonym that is another topic word ("vanitas" for the "skull" a vanitas topic
    # promises) would let the subject verify its own promise; the promise's own word stays.
    promise_cues = {
        p: tuple(syn for syn in MOTIF_SYNONYMS[p]
                 if not any(_same_term(stem(w), a) for w in _WORD_RE.findall(normalize_text(syn))
                            for a in anchors if not _is_promise_word(a, p)))
        for p in promises
    }
    return SemanticProfile(
        named_terms=named,
        required_promises=required,
        promise_cues=promise_cues,
        constraints=tuple(constraints),
        lead_subject=lead,
        co_leads=co_leads,
        lead_enforced=lead_enforced,
        senses=senses,
        promises=tuple(promises),
        comparison_sides=tuple(sides),
        comparative=comparative,
    )


# --- Artwork side -------------------------------------------------------------


def _text_fields(artwork: Mapping[str, Any]) -> dict[str, str]:
    def _join(val: Any) -> str:
        if isinstance(val, str):
            return val
        if isinstance(val, Iterable):
            return " ".join(str(v) for v in val)
        return str(val or "")

    subjects = _join(artwork.get("subjects") or artwork.get("subjects_json") or artwork.get("tags") or "")
    technique = _join(artwork.get("medium") or artwork.get("artistic_technique_json") or "")
    return {
        "title": _norm(artwork.get("title")),
        "subjects": _norm(subjects),
        "description": _norm(artwork.get("description")),
        "classification": _norm(" ".join(str(artwork.get(k) or "") for k in ("classification", "primary_type", "department"))),
        "technique": _norm(technique),
        "culture": _norm(" ".join(str(artwork.get(k) or "") for k in (
            "culture", "cultural_origin", "origin_place", "style_or_period", "movement_style", "region"))),
    }


def _periods_named(text: str) -> list[str]:
    """Period terms named in ``text``, longest first ("post-impressionism" is not "impressionism")."""
    found: list[str] = []
    for term in sorted(PERIOD_SPANS, key=len, reverse=True):
        phrase = normalize_text(term)
        if _contains_phrase(text, phrase):
            found.append(term)
            text = re.sub(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", " ", text)
    return found


def _museum_period_labels(artwork: Mapping[str, Any]) -> list[str]:
    """Period terms in the holding museum's own style, movement and subject labels.

    Wikidata statements (P135 movement, depicts) and Wikidata-imported records are not
    labels the museum asserts, so they never decide a period.
    """
    from src.curatorial_selector import _record_is_derived

    if _record_is_derived(artwork):
        return []
    derived = {str(t).strip().lower() for t in artwork.get("derived_subject_terms") or ()}
    subjects = artwork.get("subjects") or ()
    if isinstance(subjects, str):
        subjects = [subjects]
    parts = [str(artwork.get(k) or "") for k in ("style_or_period", "movement_style", "style")]
    parts += [str(x) for x in subjects if str(x).strip().lower() not in derived]
    return _periods_named(_norm(" ".join(parts)))


def _style_verdict(required: str, named: Sequence[str], where: str) -> dict[str, Any] | None:
    """Satisfied when ``named`` includes the required period, contradicted when it names another one."""
    want = _period_family(required)
    families = [_period_family(t) for t in named]
    if want in families:
        return {"status": SATISFIED, "observed": f"{where}: {required}"}
    others = [t for t, fam in zip(named, families) if fam != want and fam not in _UMBRELLA_PERIODS]
    if others and want not in _UMBRELLA_PERIODS:
        return {"status": CONTRADICTED, "observed": f"{where}: {others[0]}"}
    return None


def infer_work_type(artwork: Mapping[str, Any]) -> str | None:
    f = _text_fields(artwork)
    cls = f["classification"]
    # Explicit classification wins unless it is the ambiguous "Painting & Drawing".
    if "drawing" in cls and "painting" not in cls:
        return "drawing"
    if re.search(r"\b(print|etching|engraving|woodblock|lithograph|woodcut)", cls):
        return "print"
    if "photograph" in cls:
        return "photograph"
    if "sculpture" in cls:
        return "sculpture"
    for wt, pattern in _WORK_TYPE_EVIDENCE:
        if pattern.search(f["technique"]):
            return wt
    if "painting" in cls:
        return "painting"
    return None


def _work_years(artwork: Mapping[str, Any]) -> tuple[int, int] | None:
    from src.curatorial_selector import parse_year_span

    for key in ("creation_date", "date_text", "creation_date_display", "date_display", "date", "year"):
        span = parse_year_span(artwork.get(key))
        if span:
            return span
    return None


def _genre_verdict(genre: str, f: Mapping[str, str]) -> dict[str, Any]:
    spec = GENRES[genre]
    title = f["title"]

    def _first(words: Sequence[str]) -> int:
        hits = [m.start() for w in words
                for m in [re.search(rf"(?<![a-z]){re.escape(normalize_text(w.strip()))}(?![a-z])", title)] if m]
        return min(hits) if hits else 10**6

    # The title's head decides: "Woman in Front of a Still Life" is a figure scene even if
    # the museum tags it "still life"; "Still Life with Herring" stays a still life.
    ev_pos, contra_pos = _first(spec["evidence"]), _first(spec["contradiction"])
    if contra_pos < ev_pos:
        return {"status": CONTRADICTED, "observed": "title head: " + title[contra_pos:contra_pos + 24].strip()}
    text = title + f["subjects"] + f["classification"]
    if any(_contains_phrase(text, e) for e in spec["evidence"]):
        return {"status": SATISFIED, "observed": genre}
    cues = [w for w in spec["contradiction"] if _contains_phrase(f["title"] + f["subjects"], w.strip())]
    if cues:
        return {"status": CONTRADICTED, "observed": "scene: " + ", ".join(cues[:3])}
    return {"status": UNKNOWN, "observed": None}


def _check_constraint(c: Constraint, artwork: Mapping[str, Any], f: Mapping[str, str]) -> dict[str, Any]:
    if c.facet == "work_type":
        media = [v for v in c.values if v in _MEDIUM_EVIDENCE]
        if media:
            medium = lead_medium(artwork)
            if medium in media:
                return {"status": SATISFIED, "observed": medium}
            if not [v for v in c.values if v not in _MEDIUM_EVIDENCE]:
                # Only media were named ("in Watercolor"): another lead technique contradicts.
                observed = medium or infer_work_type(artwork)
                return {"status": CONTRADICTED if observed else UNKNOWN, "observed": observed}
        observed = infer_work_type(artwork)
        if observed is None:
            return {"status": UNKNOWN, "observed": None}
        # East Asian ink paintings and watercolours count as painting; a drawing never does.
        return {"status": SATISFIED if observed in c.values else CONTRADICTED, "observed": observed}
    if c.facet == "period" and c.span:
        # The museum's own style or movement label decides before the date: a 1760 work
        # labelled Rococo is not Neoclassical because its date falls in the span.
        if c.values and c.values[0] in PERIOD_SPANS:
            verdict = _style_verdict(c.values[0], _museum_period_labels(artwork), "label")
            if verdict is not None:
                return verdict
        years = _work_years(artwork)
        if years is None:
            return {"status": UNKNOWN, "observed": None}
        lo, hi = c.span
        start, end = years
        mid = (start + end) / 2
        ok = (lo - PERIOD_TOLERANCE_YEARS) <= mid <= (hi + PERIOD_TOLERANCE_YEARS)
        return {"status": SATISFIED if ok else CONTRADICTED, "observed": f"{start}-{end}"}
    if c.facet == "genre":
        verdicts = [_genre_verdict(g, f) for g in c.values]
        for status in (SATISFIED, UNKNOWN):
            hit = next((v for v in verdicts if v["status"] == status), None)
            if hit is not None:
                return hit
        return verdicts[0]
    if c.facet == "depicted_style":
        # A style that describes what the work shows ("Gothic Cathedral"): a 1660 painting
        # can show a Gothic church, so only the text and labels decide, never the date.
        named = _periods_named(f["title"] + " " + f["description"])
        named += [t for t in _museum_period_labels(artwork) if t not in named]
        verdict = _style_verdict(c.values[0], named, "named")
        return verdict or {"status": UNKNOWN, "observed": None}
    if c.facet == "place":
        shown = f["title"] + f["subjects"] + f["description"] + f["culture"]
        if any(_contains_phrase(shown, cue) for cue in c.values):
            return {"status": SATISFIED, "observed": "place named"}
        others = [side for side, cues in _SIDE_CUES.items()
                  if cues != c.values and side != "european"
                  and any(_contains_phrase(f["title"] + f["culture"], cue) for cue in cues)]
        if others:
            return {"status": CONTRADICTED, "observed": others[0]}
        return {"status": UNKNOWN, "observed": None}
    if c.facet == "space":
        want = c.values[0]
        other = "exterior" if want == "interior" else "interior"
        title = f["title"]
        if any(_contains_phrase(title, w) if not w.startswith(" ") else w in title for w in SPACE_EVIDENCE[want]):
            return {"status": SATISFIED, "observed": want}
        if any(_contains_phrase(title, w.strip()) if not w.startswith(" ") else w in title for w in SPACE_EVIDENCE[other]):
            return {"status": CONTRADICTED, "observed": other}
        return {"status": UNKNOWN, "observed": None}
    return {"status": UNKNOWN, "observed": None}


def _sense_of_work(subject: str, f: Mapping[str, str]) -> tuple[str | None, dict[str, int]]:
    entry = SENSE_LEXICON[subject]
    text = f["title"] + f["subjects"] + f["description"]
    scores: dict[str, int] = {}
    for name, sense in entry["senses"].items():
        score = sum(3 for p in sense.get("phrases", ()) if _contains_phrase(text, p))
        score += sum(1 for c in sense.get("cues", ()) if _contains_phrase(text, c))
        score += sum(2 for c in sense.get("cultures", ()) if _contains_phrase(f["culture"], c))
        # "Narcissus calathinus": a Latin species name marks a botanical record.
        if sense.get("binomial") and re.search(rf"\b{re.escape(subject)}\s+[a-z]+(?:us|um|a|is|ii|ae|ata|ens)\b",
                                                 f["title"]):
            score += 3
        if score:
            scores[name] = score
    if not scores:
        return None, scores
    best = max(scores.items(), key=lambda kv: kv[1])
    return best[0], scores


_QUALIFIED_VARIANT_RE_TMPL = r"\b{anchor}\w*\s+to\s+(?:the\s+|saint\s+|st\.?\s+)?([a-z]+)"
# "Annunciation to Mary" / "to the Virgin" name the standard scene, not a variant.
_CANONICAL_RECIPIENTS: frozenset[str] = frozenset({"mary", "virgin", "our", "madonna", "maria"})


def assess_semantics(
    artwork: Mapping[str, Any],
    sem: SemanticProfile,
    *,
    anchor_hits: Mapping[str, Sequence[str]],
    title_en: str = "",
) -> dict[str, Any]:
    """Check one artwork against the topic's commitments. Never raises; reports unknowns."""
    f = _text_fields(artwork)
    checks: list[dict[str, Any]] = []
    for c in sem.constraints:
        res = _check_constraint(c, artwork, f)
        checks.append({"facet": c.facet, "required": list(c.values), **res, "source": c.source})

    sense_result: dict[str, Any] | None = None
    for subject, topic_sense in sem.senses.items():
        if not any(h.startswith(subject[:6]) for h in anchor_hits):
            continue
        work_sense, scores = _sense_of_work(subject, f)
        if work_sense is None:
            status = UNKNOWN
        elif work_sense == topic_sense or scores.get(topic_sense, 0) >= scores[work_sense]:
            status = SATISFIED
        elif SENSE_LEXICON[subject].get("kind") == "episode":
            status = "other_episode"
        else:
            status = CONTRADICTED
        sense_result = {"subject": subject, "topic_sense": topic_sense, "work_sense": work_sense,
                        "status": status, "scores": scores}
        if status == CONTRADICTED:
            break

    # "Annunciation to the Shepherds" when the title says only "Annunciation": a
    # different, qualified subject. Unknown variants are flagged, not accepted.
    variant = None
    title_norm = normalize_text(title_en)
    for a in anchor_hits:
        m = re.search(_QUALIFIED_VARIANT_RE_TMPL.format(anchor=re.escape(a[:6])), f["title"])
        if m and m.group(1) not in _CANONICAL_RECIPIENTS and m.group(0).strip() not in title_norm:
            variant = m.group(0).strip()
            break

    # "kimono with wave and flower pattern": the subject word only names a decoration.
    decorative = None
    for a in anchor_hits:
        m = re.search(rf"\b{re.escape(a[:5])}\w*(?:\s+\w+){{0,2}}\s+(pattern|patterns|design|decoration|motif|border|"
                      rf"ornament|print)\b", f["title"])
        if m or re.search(rf"\bwearing\b[^,;]*\b{re.escape(a[:5])}", f["title"]):
            decorative = (m.group(0) if m else "worn decoration").strip()
            break

    lead_hit = sem.lead_subject is None or any(
        h.startswith(lead[:6]) for h in anchor_hits for lead in (sem.lead_subject, *sem.co_leads))

    text = f["title"] + f["subjects"] + f["description"]
    promise_hits = [p for p in sem.promises
                    if any(_contains_phrase(text, s) for s in sem.promise_cues.get(p, MOTIF_SYNONYMS[p]))]

    # A promise is met when the metadata shows it, when the work hits it as a topic term, or
    # when the work's verified story includes it (Narcissus myth -> the pool).
    entailed: set[str] = set()
    if sense_result and sense_result["status"] == SATISFIED:
        spec = SENSE_LEXICON[sense_result["subject"]]["senses"].get(sense_result["topic_sense"], {})
        story = _norm(" ".join([*spec.get("cues", ()), *spec.get("phrases", ())]))
        entailed = {p for p in sem.required_promises
                    if p in MOTIF_SYNONYMS and any(_contains_phrase(story, s) for s in sem.promise_cues.get(p, ()))}
    from src.curatorial_relevance import _same_term

    promise_met = [
        p for p in sem.required_promises
        if p in promise_hits or p in entailed or any(h == p or _same_term(h, p) for h in anchor_hits)
    ]

    other_episode = bool(sense_result and sense_result["status"] == "other_episode")
    contradicted = [c for c in checks if c["status"] == CONTRADICTED]
    unknown = [c for c in checks if c["status"] == UNKNOWN]
    if sense_result and sense_result["status"] == CONTRADICTED:
        contradicted.append({"facet": "sense", **sense_result})
    if sense_result and sense_result["status"] == UNKNOWN:
        unknown.append({"facet": "sense", **sense_result})
    return {
        "checks": checks,
        "sense": sense_result,
        "qualified_variant": variant,
        "lead_subject_hit": lead_hit,
        "decorative_motif": decorative,
        "other_episode": sense_result["work_sense"] if other_episode else None,
        "promise_hits": promise_hits,
        "promise_required": list(sem.required_promises),
        "promise_met": promise_met,
        "promise_unmet": bool(sem.required_promises) and not promise_met,
        "contradictions": [f"{c['facet']}:{c.get('observed') or c.get('work_sense')}" for c in contradicted],
        "unknowns": [c["facet"] for c in unknown],
    }


# Words that place a work on one side of a "Dutch vs French" comparison.
_SIDE_CUES: dict[str, tuple[str, ...]] = {
    "dutch": ("dutch", "netherlands", "netherlandish", "holland", "haarlem", "amsterdam", "leiden", "utrecht",
              "delft"),
    "flemish": ("flemish", "flanders", "antwerp", "belgium", "belgian", "brussels"),
    "french": ("french", "france", "paris"),
    "italian": ("italian", "italy", "venice", "venetian", "florence", "florentine", "rome", "roman", "naples"),
    "spanish": ("spanish", "spain", "madrid", "seville"),
    "english": ("english", "british", "england", "britain", "london"),
    "german": ("german", "germany", "prussia", "prussian"),
    "nordic": ("danish", "denmark", "copenhagen", "swedish", "sweden", "norwegian", "norway"),
    "swiss": ("swiss", "switzerland"),
    "russian": ("russian", "russia", "moscow", "petersburg", "soviet"),
    "american": ("american", "united states", "new york", "boston", "philadelphia"),
    "japanese": ("japanese", "japan", "edo"),
    "chinese": ("chinese", "china", "ming", "qing"),
    "islamic": ("islamic", "persian", "iran", "ottoman", "mughal", "arab"),
    "european": ("europe", "european"),
}


def comparison_side(artwork: Mapping[str, Any], sides: Sequence[str]) -> str | None:
    """Which named side of a comparison a work belongs to, from origin metadata only."""
    f = _text_fields(artwork)
    origin = f["culture"] + _norm(artwork.get("context_region") or artwork.get("context_culture") or "")
    hits = [s for s in sides if any(_contains_phrase(origin, c) for c in _SIDE_CUES.get(s, (s,)))]
    return hits[0] if len(hits) == 1 else None
