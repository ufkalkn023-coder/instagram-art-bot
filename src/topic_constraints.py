"""Hard topic constraints derived from the topic definition (round 3, 2026-12-09).

The launch-stock fit scan found works that met a topic's keywords but not what its title
promises: Sargent and Manet in "Persian and Mughal Painting" (matched only "garden"), Mughal
gum tempera on paper in "Gold Leaf and Egg Tempera on ... Panels", Hokusai paintings in a
woodblock topic. Four root causes are fixed here and in the selector:

a) culture adjectives in the topic are a hard filter, not one keyword in an any-of pool;
b) technique/support words in the title and ``medium_hints`` eliminate works, not only score;
c) period words in the title become a year range when the criteria have none;
d) several museum impressions of one print collapse to one (selector).

Culture rule (curator layer 1b lesson, STATE.md): metadata that names another culture rejects
a work; silent metadata rejects only for non-Western topics, because Western museums often
leave the culture field empty (Pearls, Antwerp).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

# family -> (topic-text pattern, work-evidence pattern, western)
CULTURE_FAMILIES: dict[str, tuple[str, str, bool]] = {
    "persian": (r"\bpersian\b|\biranian\b", r"persia|iran|safavid|timurid|bukhara|herat|tabriz|shiraz|isfahan|qajar", False),
    "mughal": (r"\bmughal\b", r"mughal|india", False),
    "indian": (r"\bindian\b(?! ocean)", r"india|mughal|rajasthan|pahari|deccan", False),
    "chinese": (r"\bchinese\b", r"china|chinese", False),
    "japanese": (r"\bjapanese\b", r"japan", False),
    "korean": (r"\bkorean\b", r"korea", False),
    "islamic": (r"\bislamic\b", r"islamic|persia|iran|ottoman|mughal|arab|egypt|syria|turkey|safavid|mamluk", False),
    "ottoman": (r"\bottoman\b", r"ottoman|turkey|turkish|istanbul", False),
    "italian": (r"\bitalian\b|\bflorentine\b|\bvenetian\b|\bsienese\b", r"ital|florence|venice|venetian|siena|rome|roman|milan|naples|bologna", True),
    "dutch": (r"\bdutch\b", r"dutch|netherland|holland", True),
    "flemish": (r"\bflemish\b", r"flemish|flanders|antwerp|bruges|brussels|belgi|southern netherlands", True),
    "french": (r"\bfrench\b", r"fran|french|paris", True),
    "spanish": (r"\bspanish\b", r"spain|spanish|madrid|seville|toledo", True),
    "german": (r"\bgerman\b", r"german|nuremberg|augsburg|cologne", True),
    "british": (r"\bbritish\b|\benglish\b", r"england|english|britain|british|scotland|scottish", True),
    "american": (r"\bamerican\b", r"united states|america", True),
    "european": (r"\beuropean\b", r"europe|ital|dutch|netherland|flem|fran|spain|german|england|british|austria|bohemia", True),
}
_ASIAN_OR_ISLAMIC = {name for name, (_, _, western) in CULTURE_FAMILIES.items() if not western}
# A culture adjective constrains the works only when it qualifies what was made ("Persian and
# Mughal Painting", "Chinese Art", "European Portraiture"), not a route ("to Dutch Tables").
_ART_NOUNS = (
    r"art|arts|artists?|paintings?|painters?|miniatures?|manuscripts?|portraits?|portraiture|"
    r"still lifes?|still lives|landscapes?|scrolls?|prints?|printmaking|woodblocks?|woodcuts?|"
    r"ceramics|sculpture|icons?|school|masters?|baroque|renaissance|studios?|drawings?|"
    r"watercolou?rs?|bouquets?|albums?|screens?"
)
_CULTURE_FIELDS = ("culture", "cultural_origin", "context_culture", "context_cultural_origin", "origin_place")
_CULTURE_SUPPORT_FIELDS = ("department", "classification", "style_or_period", "movement_style")

# Title technique/support words -> (required medium pattern, forbidden medium pattern)
MEDIA_RULES: dict[str, tuple[str, str]] = {
    "panel": (r"panel|wood|poplar|oak|linden|lime", ""),
    "egg tempera": (r"tempera", r"gum tempera|opaque watercolou?r"),
    "copper": (r"copper", ""),
    "tempera": (r"tempera", ""),
    "gold": (r"gold|gilt|gilded", ""),
    "woodblock": (r"woodblock|woodcut|print", ""),
    "watercolor": (r"watercolou?r", ""),
    "pastel": (r"pastel", ""),
    "etching": (r"etching", ""),
    "fresco": (r"fresco", ""),
    "ink": (r"\bink\b", ""),
    "oil": (r"\boil\b", ""),
    "print": (r"print|woodcut|etching|engraving|lithograph|aquatint|mezzotint", ""),
}
# Title support phrase ("on Medieval and Early Renaissance Panels") -> media rule.
_SUPPORT_RE = re.compile(r"\bon\s+(?:[a-z'-]+\s+){0,5}?(panels?|copper)\b")
_EGG_TEMPERA_RE = re.compile(r"\begg[- ]tempera\b")
# Period words -> year span. A period word constrains only when it qualifies what was made
# ("Medieval ... Panels", "Baroque Painting"), not a subject ("Medieval Stone", "Gothic Cathedral").
PERIOD_RULES: tuple[tuple[str, tuple[int, int]], ...] = (
    (r"early renaissance", (1400, 1530)),
    (r"high renaissance", (1480, 1540)),
    (r"(?<!early )(?<!high )renaissance", (1400, 1620)),
    (r"medieval|middle ages", (1000, 1500)),
    (r"baroque", (1590, 1760)),
    (r"rococo", (1720, 1790)),
    (r"pre-raphaelite", (1848, 1910)),
    (r"impressionis[mt]", (1860, 1915)),
)
_PERIOD_NAMES = r"(?:early |high |late )?(?:renaissance|medieval|baroque|rococo)"
_PERIOD_ART_NOUNS = (
    r"art|arts|artists?|paintings?|painters?|panels?|canvases|portraits?|portraiture|allegor(?:y|ies)|"
    r"gospels?|manuscripts?|reliquar(?:y|ies)|stained glass|glass|sculpture|medals?|studios?|school|"
    r"masters?|brotherhood|form|icons?|altarpieces?|frescoes|prints?|drawings?"
)
_GAP_WORD = r"(?!(?:and|or|in|of|on|from|to|vs|versus|across|inside|by|with|the|a)\b)[a-z'-]+"
_CENTURY_RE = re.compile(r"\b(1[0-9])(?:th|st|nd|rd)-?(?:\s+and\s+(1[0-9])(?:th|st|nd|rd))?[- ]century\b", re.I)
_EXPLICIT_RANGE_RE = re.compile(r"\((1[0-9]{3})\s*[-\u2013]\s*(1[0-9]{3}|20[0-2][0-9])\)")
_SIDES_RE = re.compile(r"\s+(?:vs\.?|versus)\s+")
_FROM_TO_RE = re.compile(r"\bfrom\s+(.+?)\s+to\s+(.+)$")


def _title_sides(title: str) -> list[str]:
    """Sides of a comparison or a trajectory title; a plain title is one side."""
    head, _, tail = title.rpartition(":")
    body = tail if _SIDES_RE.search(tail) or _FROM_TO_RE.search(tail) else title
    if _SIDES_RE.search(body):
        return _SIDES_RE.split(body)
    m = _FROM_TO_RE.search(body)
    if m:
        return [m.group(1), m.group(2)]
    return [title]


def _side_cultures(text: str) -> list[str]:
    """Cultures of one title side. At least one adjective must qualify an art noun; then every
    culture adjective of the side joins ("Japanese Woodblocks and French Impressionist ...")."""
    qualified = [
        name for name, (pat, _, _) in CULTURE_FAMILIES.items()
        if re.search(rf"(?:{pat})(?:\s+(?:and|or)\s+[a-z'-]+)?(?:\s+{_GAP_WORD}){{0,2}}?\s+(?:{_ART_NOUNS})\b", text)
    ]
    if not qualified:
        return []
    return [name for name, (pat, _, _) in CULTURE_FAMILIES.items() if re.search(pat, text)]


def _side_years(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern, span in PERIOD_RULES:
        # "Baroque Painting"; "Medieval and Early Renaissance Panels" (the first name borrows
        # the shared noun).
        qualified = rf"\b(?:{pattern})(?:\s+and\s+{_PERIOD_NAMES})?(?:\s+{_GAP_WORD}){{0,2}}?\s+(?:{_PERIOD_ART_NOUNS})\b"
        if re.search(qualified, text):
            spans.append(span)
    for first, second in _CENTURY_RE.findall(text):
        for c in (first, second):
            if c:
                spans.append(((int(c) - 1) * 100, (int(c) - 1) * 100 + 99))
    return spans


def _medium_text(item: Mapping[str, Any]) -> str:
    from src.artwork_metadata import display_medium  # translates Dutch museum media

    raw = str(item.get("medium") or "")
    return f"{display_medium(raw)} {raw}".lower()


@dataclass(frozen=True)
class TopicConstraints:
    cultures: tuple[str, ...] = ()
    media_terms: tuple[str, ...] = ()  # every term must hold
    hint_terms: tuple[str, ...] = ()   # any one must hold (medium_hints)
    year_range: tuple[int, int] | None = None

    def culture_verdict(self, item: Mapping[str, Any]) -> str | None:
        """None when the work fits; otherwise 'culture_mismatch' or 'culture_unverified'."""
        if not self.cultures:
            return None
        own = " ".join(str(item.get(k) or "") for k in _CULTURE_FIELDS).lower()
        support = " ".join(str(item.get(k) or "") for k in _CULTURE_SUPPORT_FIELDS).lower()
        evidence = f"{own} {support}"
        if any(re.search(CULTURE_FAMILIES[c][1], evidence) for c in self.cultures):
            return None
        named_elsewhere = [n for n, (_, pat, _) in CULTURE_FAMILIES.items() if n not in self.cultures and re.search(pat, own)]
        if named_elsewhere:
            return "culture_mismatch"
        # Silent metadata rejects only when every topic culture is non-Western: a mixed
        # comparison (Dutch and Chinese flowers) keeps silent Western works.
        if all(c in _ASIAN_OR_ISLAMIC for c in self.cultures):
            return "culture_unverified"
        return None

    def medium_ok(self, item: Mapping[str, Any]) -> bool:
        text = _medium_text(item)
        for term in self.media_terms:
            need, forbid = MEDIA_RULES[term]
            if not re.search(need, text) or (forbid and re.search(forbid, text)):
                return False
        if self.hint_terms and not any(re.search(MEDIA_RULES.get(h, (re.escape(h), ""))[0], text) for h in self.hint_terms):
            return False
        return True


def derive_topic_constraints(topic: Mapping[str, Any]) -> TopicConstraints:
    """Hard constraints a topic definition states. Each comparison side must state a constraint
    of a kind, otherwise that kind is dropped ("Ancient Vases vs Baroque Canvases")."""
    criteria = topic.get("selection_criteria") or {}
    title = str(topic.get("title_en") or "").lower()
    sides = _title_sides(title)

    cultures: list[str] = []
    if not criteria.get("artist"):  # an artist topic is already constrained by the artist
        # Title only: a description names some participants of a dialogue ("inspired Dutch
        # still lifes" in a China-to-Dutch porcelain topic), never the whole set.
        per_side = [_side_cultures(side) for side in sides]
        if all(per_side):
            cultures = list(dict.fromkeys(c for side in per_side for c in side))
        if "mughal" in cultures and "indian" in cultures:
            cultures.remove("indian")

    media: list[str] = []
    if len(sides) == 1:
        support = _SUPPORT_RE.search(title)
        if support:
            media.append("panel" if support.group(1).startswith("panel") else "copper")
            # Media named before the support phrase are part of the same requirement:
            # "Gold Leaf and Egg Tempera on ... Panels" needs gold as well.
            if re.search(r"\bgold (?:leaf|ground)\b", title[: support.start()]):
                media.append("gold")
        if _EGG_TEMPERA_RE.search(title):
            media.append("egg tempera")
    # Curated medium_hints are the topic's own technique definition: any one must hold.
    hints = tuple(dict.fromkeys(str(h).lower().split()[0] for h in (criteria.get("medium_hints") or ()) if str(h).strip()))

    year_range: tuple[int, int] | None = None
    if not criteria.get("year_range") and criteria.get("exact_year") is None:
        explicit = _EXPLICIT_RANGE_RE.search(title)
        if explicit:
            year_range = (int(explicit.group(1)), int(explicit.group(2)))
        else:
            per_side = [_side_years(side) for side in sides]
            if all(per_side):
                spans = [span for side in per_side for span in side]
                year_range = (min(s[0] for s in spans), max(s[1] for s in spans))
    return TopicConstraints(tuple(cultures), tuple(media), hints, year_range)
