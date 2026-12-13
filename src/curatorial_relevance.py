"""Deterministic topic-to-artwork relevance for curatorial selection and editorial QA.

Every carousel topic is first turned into a ``TopicProfile``: the story it tells,
the subject terms that define it (anchors), terms with a looser but still
explainable link (related), and mood or composition words that can never justify
an artwork on their own (generic). Each artwork is then assessed against that
profile from museum metadata only and classified as:

* ``primary``: an anchor term appears in a strong field (title, museum subject
  tags, or a field that defines the topic, such as the artist for artist topics).
* ``secondary``: a related term appears in a strong field, an anchor appears only
  in supporting prose, or several distinct generic cues appear in the title.
* ``rejected``: nothing in the metadata ties the work to the topic.

The module never calls a model, never fetches the network, and fails closed: a
topic whose profile yields no usable evidence terms qualifies nothing unless the
topic has hard structural criteria (artist, exact year, or year range).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.curatorial_selector import (
    _BIOGRAPHICAL_MENTION_RE,
    _COMPANION_REFERENCE_RE,
    _is_person_name_hit,
    DERIVED_FIELD_BASE,
    _split_structured_and_prose_fields,
    _strip_html,
    matches_artist_criteria,
    matches_exact_year,
    matches_year_range,
)
from src.editorial_memory import normalize_text
from src.text_folding import fold_diacritics

PRIMARY = "primary"
SECONDARY = "secondary"
REJECTED = "rejected"

# Words that never carry subject meaning in a topic title or search query.
_STOPWORDS: frozenset[str] = frozenset(
    """
    a an the and or of in on at by for from with to into onto over under as is are was were be
    its it this that these those their his her our your vs versus across between through about
    when what why how who where which while than then also not no nor only just very more most
    one two three four five first last other others same different each every all any both
    six seven eight nine ten eleven twelve twenty hundred thousand
    minute minutes hour hours
    seen made makes making painted paint paints painting paintings art arts artwork artworks work
    works museum museums collection collections picture pictures image images artist artists
    painter painters used use uses using
    grand great
    themselves themselve ourselves ourselve yourselves yourselve himself herself itself myself yourself
    oneself them they theirs him she hers ours yours
    """.split()
)

# Mood, composition, medium, and period words. They describe how a work looks,
# not what it is about, so they can never qualify an artwork alone.
_GENERIC_TERMS: frozenset[str] = frozenset(
    """
    print prints etching etchings drawing drawings woodblock woodcut oil oils canvas panel watercolor
    watercolour sketch sketches study studies view views scene scenes figure figures portrait portraits
    woman women man men people person child children boy boys girl girls lady gentleman
    interior interiors room rooms seated sitting standing window windows door doors doorway doorways
    threshold thresholds light lights lit dark darkness shadow shadows quiet silence silent still
    stillness life color colour colors colours red blue green gold golden white black yellow small
    large big detail details hidden corner corners modern ancient old new early late classical
    neoclassical baroque renaissance rococo romantic gothic medieval european dutch french italian
    english german spanish flemish american japanese chinese time moment moments world form forms
    contemplation shock brevity pleasure pleasures beauty story stories subject subjects culture
    cultures century centuries year years history historical age era style styles landscape
    landscapes nature mood power mystery weight sculpted sculpting vision visions voice voices
    tradition traditions everyday daily meaning meanings human humans tiny facing looking glance
    gaze moving motion vast vastness strange secret secrets lost found
    """.split()
)

# Words that name too many different subjects to anchor a topic when the topic
# also has a more specific anchor ("Mary" in "Mary Magdalene").
_AMBIGUOUS_TERMS: frozenset[str] = frozenset(
    {"mary", "saint", "st", "holy", "christ", "virgin", "john", "god", "king", "queen", "lord"}
)

# Classifier nouns that only say what kind of thing their partner word is: "Edo period",
# "Ming dynasty", "barber shop". General vocabulary, never a topic list.
_CLASSIFIER_QUALIFIERS: frozenset[str] = frozenset(
    {"period", "epoch", "dynasty", "reign", "shop", "store", "workshop"}
)

_REFLEXIVE_PRONOUNS: frozenset[str] = frozenset(
    {"themselve", "ourselve", "yourselve", "himself", "herself", "itself", "myself", "yourself", "oneself"}
)

_STYLE_CATEGORIES: frozenset[str] = frozenset({"art_movement"})
_CITY_CATEGORIES: frozenset[str] = frozenset({"geography_city"})
_PLACE_CATEGORIES: frozenset[str] = frozenset({"geography_city", "cross_cultural_dialogue"})
_TECHNIQUE_CATEGORIES: frozenset[str] = frozenset({"artistic_technique"})
_ARTIST_CATEGORIES: frozenset[str] = frozenset({"artist_focus", "artist_biography"})
_STYLE_TERMS: frozenset[str] = frozenset(
    {
        "neoclassical", "baroque", "renaissance", "rococo", "romantic", "gothic", "medieval",
        "classical", "impressionism", "impressionist", "realism", "realist", "symbolism",
        "symbolist", "romanticism", "mannerism", "mannerist", "divisionism", "pointillism",
    }
)
_NATIONALITY_TERMS: frozenset[str] = frozenset(
    {"european", "dutch", "french", "italian", "english", "german", "spanish", "flemish",
     "american", "japanese", "chinese"}
)

_TOKEN_RE = re.compile(r"[a-z][a-z'\-]*[a-z]|[a-z]")

FIELD_STRENGTH: dict[str, float] = {
    "title": 1.0,
    "main_subject": 0.9,
    "subjects": 0.85,
    "artist": 0.8,
    "context": 0.75,
    "medium": 0.7,
    "classification": 0.65,
    "description": 0.5,
}
# Facts asserted only by a secondary source keep the strength of the field they stand for,
# but never count as strong (primary) evidence on their own.
FIELD_STRENGTH.update({name: FIELD_STRENGTH[base] for name, base in DERIVED_FIELD_BASE.items()})
_DERIVED_FIELDS: frozenset[str] = frozenset(DERIVED_FIELD_BASE)

# Primary share required of a finished carousel (cover included).
MIN_PRIMARY_SHARE = 0.5
MIN_PRIMARY_WORKS = 2


def stem(token: str) -> str:
    """Tiny deterministic plural stemmer, enough to align title and query terms."""
    tok = token.lower().strip("'-")
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith(("ches", "shes", "sses", "xes", "zes")):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def _same_term(a: str, b: str) -> bool:
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 5 and longer.startswith(shorter)


def _tokens(text: str) -> list[str]:
    return [stem(t) for t in _TOKEN_RE.findall(normalize_text(text)) if len(t) >= 3]


def _title_head(title: str) -> str:
    head = title.split(":", 1)[0] if ":" in title else title
    # Drop trailing medium or period qualifiers: "... in Neoclassical Art", "... in Painting".
    return re.split(r"\s+(?:in|across|through)\s+(?=[A-Z0-9])", head, maxsplit=1)[0]


@dataclass(frozen=True)
class TopicProfile:
    """Curatorial intent derived from a topic record before any artwork is chosen."""

    topic_id: str
    title_en: str
    category: str
    story_en: str
    anchor_terms: tuple[str, ...]
    related_terms: tuple[str, ...]
    modifier_terms: tuple[str, ...]
    generic_terms: tuple[str, ...]
    artist: str | None = None
    exact_year: int | None = None
    year_range: tuple[int, int] | None = None
    term_display: Mapping[str, str] = field(default_factory=dict)
    # "query" when anchors are echoed by both the title and the search queries,
    # "title_head" when they come from the title alone (weaker, often poetic wording).
    anchor_source: str = "none"
    # Anchors that only ever appear together in a query ("Prodigal Son", "Pre-Raphaelite")
    # form a compound: each member counts only when all members co-occur in one field.
    anchor_groups: tuple[tuple[str, ...], ...] = ()
    compound_only_anchors: frozenset[str] = frozenset()
    # Period, genre, space, medium, sense, lead subject and motif promises the title makes.
    semantics: Any = None

    def display(self, term: str) -> str:
        return self.term_display.get(term, term)

    @property
    def structural(self) -> bool:
        return bool(self.artist or self.exact_year is not None or self.year_range)

    @property
    def structural_is_subject(self) -> bool:
        """True when the artist or the date itself is what the topic is about."""
        if self.artist:
            return True
        if self.exact_year is not None or self.year_range:
            return self.anchor_source != "query"
        return False

    @property
    def derivable(self) -> bool:
        return bool(self.anchor_terms or self.related_terms or self.structural)

    @property
    def search_terms(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.anchor_terms, *self.related_terms)))

    def selection_rule_en(self) -> str:
        parts: list[str] = []
        if self.artist:
            parts.append(f"works by {self.artist}")
        if self.exact_year is not None:
            parts.append(f"works dated exactly {self.exact_year}")
        if self.year_range:
            parts.append(f"works dated {self.year_range[0]}-{self.year_range[1]}")
        if self.anchor_terms:
            parts.append("title or museum subject naming " + ", ".join(map(self.display, self.anchor_terms)))
        primary = "; ".join(parts) or "none (topic has no verifiable subject terms)"
        secondary = ", ".join(map(self.display, self.related_terms)) or "none"
        excluded = ", ".join(self.generic_terms[:6]) or "n/a"
        return (
            f"Primary: {primary}. Secondary: {secondary}, or an anchor named only in curator prose. "
            f"Never enough alone: mood or composition words ({excluded})."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_id": self.topic_id,
            "title_en": self.title_en,
            "category": self.category,
            "story_en": self.story_en,
            "anchor_terms": list(self.anchor_terms),
            "related_terms": list(self.related_terms),
            "modifier_terms": list(self.modifier_terms),
            "generic_terms": list(self.generic_terms),
            "artist": self.artist,
            "exact_year": self.exact_year,
            "year_range": list(self.year_range) if self.year_range else None,
            "derivable": self.derivable,
            "anchor_source": self.anchor_source,
            "anchor_groups": [list(g) for g in self.anchor_groups],
            "structural_is_subject": self.structural_is_subject,
            "selection_rule_en": self.selection_rule_en(),
            "semantics": self.semantics.to_dict() if self.semantics is not None else None,
        }


def headline_alignment_terms(profile: TopicProfile) -> list[str]:
    """Lower-case subject terms a cover headline may name: anchors, related terms, artist surname, year."""
    terms = [profile.display(t).lower() for t in (*profile.anchor_terms, *profile.related_terms)]
    if profile.artist:
        # Single alias source: known-as names ("Rembrandt", "Bruegel") plus the surname.
        from src.artist_aliases import artist_headline_terms

        terms.extend(artist_headline_terms(profile.artist))
    if profile.exact_year is not None:
        terms.append(str(profile.exact_year))
    return terms


def headline_names_topic(headline: str, profile: TopicProfile) -> bool:
    """The editorial gate's title_content_alignment rule: the headline names what the works show.

    Long terms match on their stem (last letter dropped) so "Immortals" and "Daoist" both count.
    A structural topic (artist or date) with no derivable subject term always aligns.
    """
    terms = headline_alignment_terms(profile)
    if not terms and profile.structural:
        return True
    # Fold accents on both sides: "Zurbarán" names "zurbaran" and "Durer" names "dürer".
    text = normalize_text(str(headline or ""))
    folded = [normalize_text(term) for term in terms]
    return any(
        re.search(rf"\b{re.escape(term[:-1] if len(term) > 5 else term)}", text)
        for term in folded
        if term
    )


def cover_credit_text(artwork: Mapping[str, Any] | None) -> str:
    """The cover credit line Cover Lab prints for ``artwork`` (artist and date)."""
    if not artwork:
        return ""
    from src.cover_lab.creative_director import cover_credit_line

    artist = artwork.get("artist") or artwork.get("artist_name") or ""
    date = artwork.get("year") or artwork.get("date") or artwork.get("creation_date") or ""
    return cover_credit_line(str(artist), str(date))


def cover_names_topic(
    headline: str, profile: TopicProfile, *, subtitle: str = "", credit_line: str = ""
) -> bool:
    """Owner decision K4 (PREF-020, 2026-12-09): the topic counts as named when the cover
    headline, the cover subtitle OR the cover credit line names it."""
    return any(headline_names_topic(text, profile) for text in (headline, subtitle, credit_line) if text) or (
        not headline_alignment_terms(profile) and profile.structural
    )


def _is_generic(term: str, category: str) -> bool:
    if category in _STYLE_CATEGORIES and term in _STYLE_TERMS:
        return False
    if category in _PLACE_CATEGORIES and term in _NATIONALITY_TERMS:
        return False
    return term in _GENERIC_TERMS


def build_topic_profile(topic: Mapping[str, Any]) -> TopicProfile:
    """Derive anchors, related terms, and generic cues from a topic record."""
    criteria = topic.get("selection_criteria") or {}
    category = str(topic.get("category") or "").strip().lower()
    title = str(topic.get("title_en") or "").strip()
    queries = [str(q).strip() for q in (criteria.get("search_queries") or ()) if str(q).strip()]
    required = [str(k).strip() for k in (criteria.get("required_keywords") or ()) if str(k).strip()]
    artist = str(criteria.get("artist") or "").strip() or None
    artist_tokens = set(_tokens(artist)) if artist else set()

    # A reflexive pronoun ("Artists Looked Back at Themselves") names the self the queries
    # look for ("self-portrait"); pronouns are never subject words otherwise.
    title_terms = [("self" if t in _REFLEXIVE_PRONOUNS else t) for t in _tokens(title)]
    title_terms = [t for t in title_terms if t not in _STOPWORDS]
    head_terms = [t for t in _tokens(_title_head(title)) if t not in _STOPWORDS]

    anchors: list[str] = []
    related: list[str] = []
    modifiers: list[str] = []
    generic: list[str] = []

    def _add(bucket: list[str], term: str) -> None:
        if term not in bucket:
            bucket.append(term)

    # Curator-listed required keywords are always evidence words, never mere modifiers.
    required_terms = {t for phrase in required for t in _tokens(phrase) if t not in _STOPWORDS}

    def _classify(term: str) -> str:
        if term in artist_tokens:
            return "artist"
        if _is_generic(term, category):
            return "generic"
        return "specific"

    query_phrases: list[list[str]] = []
    for phrase in [*queries, *required]:
        toks = [t for t in _tokens(phrase) if t not in _STOPWORDS]
        if toks:
            query_phrases.append(toks)

    # Anchors: specific query terms the title also names.
    for toks in query_phrases:
        for term in toks:
            if _classify(term) != "specific":
                if _classify(term) == "generic":
                    _add(generic, term)
                continue
            if any(_same_term(term, t) for t in title_terms):
                _add(anchors, term)

    # "Open Windows" with the query "open window": the title and a query share the phrase
    # <anchor> <common noun>, so that noun is the head of the subject, not a mood cue.
    # It replaces a longer anchor that only stood in for it ("windowsill" ~ "window").
    title_seq = [t for t in _tokens(title) if t not in _STOPWORDS]
    for toks in query_phrases:
        for first, second in zip(toks, toks[1:]):
            if (first in anchors and _classify(second) == "generic" and second in required_terms
                    and any(a == first and b == second for a, b in zip(title_seq, title_seq[1:]))):
                for longer in [a for a in anchors if a != second and _same_term(a, second)]:
                    anchors.remove(longer)
                _add(anchors, second)

    anchor_source = "query" if anchors else "none"
    # A topic that is explicitly about a common motif ("Open Windows") promotes
    # that generic word to an anchor when both the title and the queries name it.
    if not anchors:
        for toks in query_phrases:
            for term in toks:
                if _classify(term) == "generic" and any(_same_term(term, t) for t in title_terms):
                    _add(anchors, term)
        if anchors:
            generic = [g for g in generic if g not in anchors]
            anchor_source = "query"
    # If no query term is echoed in the title, the head of the title names the subject.
    if not anchors:
        for term in head_terms:
            if _classify(term) == "specific":
                _add(anchors, term)
            elif _classify(term) == "generic":
                _add(generic, term)

    # A title made only of motif words ("Candlelight and Quiet Rooms") is about those motifs.
    if not anchors and not query_phrases:
        for term in head_terms:
            if _classify(term) == "generic" and term not in _STYLE_TERMS and term not in _NATIONALITY_TERMS:
                _add(anchors, term)
        generic = [g for g in generic if g not in anchors]
    if anchor_source == "none" and anchors:
        anchor_source = "title_head"
    # Related terms stand on their own in a query phrase that has no anchor;
    # terms sharing a phrase with an anchor only modify it ("Penitent Magdalene").
    for toks in query_phrases:
        phrase_has_anchor = any(any(_same_term(t, a) for a in anchors) for t in toks)
        for term in toks:
            kind = _classify(term)
            if kind != "specific" or any(_same_term(term, a) for a in anchors):
                continue
            _add(modifiers if phrase_has_anchor and term not in required_terms else related, term)

    # Ambiguous names only anchor a topic when nothing more specific exists.
    specific_anchors = [a for a in anchors if a not in _AMBIGUOUS_TERMS]
    if specific_anchors:
        for amb in [a for a in anchors if a in _AMBIGUOUS_TERMS]:
            anchors.remove(amb)
            _add(modifiers, amb)
    modifiers = [m for m in modifiers if m not in related]
    related = [r for r in related if r not in _AMBIGUOUS_TERMS]

    display: dict[str, str] = {}
    for raw in _TOKEN_RE.findall(normalize_text(" ".join([title, *queries, *required]))):
        display.setdefault(stem(raw), raw)
    groups: list[tuple[str, ...]] = []
    if anchor_source == "query":
        # A classifier qualifier ("Edo period", "barber shop") only says what kind of thing
        # its partner is. It never narrows the partner and is never evidence on its own, so
        # it leaves the anchors whenever every query naming it also names another anchor.
        def _anchors_in(toks: list[str]) -> list[str]:
            return [a for a in anchors if any(_same_term(a, t) for t in toks)]

        qualifier_only = {
            a for a in anchors if a in _CLASSIFIER_QUALIFIERS
            and all(any(o not in _CLASSIFIER_QUALIFIERS for o in _anchors_in(toks))
                    for toks in query_phrases if a in _anchors_in(toks))
        }
        for q in qualifier_only:
            anchors.remove(q)
            _add(modifiers, q)
        solo: set[str] = set()
        multi: list[tuple[str, ...]] = []
        partners = {m for m in modifiers if m not in _AMBIGUOUS_TERMS and m not in _CLASSIFIER_QUALIFIERS}
        for toks in query_phrases:
            present = tuple(dict.fromkeys(_anchors_in(toks)))
            if not present:
                continue
            # A specific partner word in the same query narrows the anchor:
            # "Paris Commune" is about the Commune, not any view of Paris.
            mates = tuple(dict.fromkeys(m for m in partners if any(_same_term(m, t) for t in toks)))
            if len(present) == 1 and not mates:
                solo.add(present[0])
            elif len(present) + len(mates) > 1:
                multi.append(present + mates)
        for group in multi:
            if not all(member in solo for member in group) and group not in groups:
                groups.append(group)
        # A city topic whose title head is the place itself ("Cairo: ...") is about that
        # place; query partners ("Cairo street", "Cairo mosque") only steer the search.
        # A head naming more ("Still Lakes of the Lake District") keeps its compounds.
        if category in _CITY_CATEGORIES:
            head_specific = {t for t in _tokens(_title_head(title))
                             if t not in _STOPWORDS and _classify(t) == "specific"}
            named = {stem(w.lower()) for q in queries for w in re.findall(r"\b[A-Z][a-z'\-]+", q)}
            if len(head_specific) == 1:
                place = next(iter(head_specific))
                if place in anchors and place in named:
                    solo.add(place)
        compound_only = frozenset(a for g in groups for a in g if a in anchors and a not in solo)
    else:
        compound_only = frozenset()
    year_range = criteria.get("year_range")
    exact_year = criteria.get("exact_year")
    profile = TopicProfile(
        topic_id=str(topic.get("topic_id") or "").strip(),
        title_en=title,
        category=category,
        story_en=str(topic.get("description_en") or "").strip(),
        anchor_terms=tuple(anchors),
        related_terms=tuple(related),
        modifier_terms=tuple(modifiers),
        generic_terms=tuple(generic),
        artist=artist,
        exact_year=int(exact_year) if exact_year is not None else None,
        year_range=(int(year_range[0]), int(year_range[1])) if year_range else None,
        term_display=display,
        anchor_source=anchor_source,
        anchor_groups=tuple(groups),
        compound_only_anchors=compound_only,
    )
    from dataclasses import replace

    from src.curatorial_semantics import build_semantic_profile

    return replace(profile, semantics=build_semantic_profile(topic, profile))


# Museum titles keep local words for a few common subjects ("Herengracht" is an
# Amsterdam canal). Each alias may close a compound word.
_TERM_ALIASES: dict[str, tuple[str, ...]] = {
    "canal": ("gracht", "canale", "kanaal"),
    "bridge": ("brug", "pont", "ponte"),
    "church": ("kerk", "eglise", "chiesa", "kirche"),
}


def _term_pattern(term: str) -> re.Pattern[str]:
    aliases = _TERM_ALIASES.get(term)
    if aliases:
        alt = "|".join(rf"\w*{re.escape(a)}" for a in aliases)
        return re.compile(rf"\b(?:{re.escape(term)}(?:s|es)?|{alt})\b", re.IGNORECASE)
    body = re.escape(term)
    if term.endswith("y"):
        body = re.escape(term[:-1]) + r"(?:y|ies)"
    elif term.endswith("e") and len(term) >= 6:
        body = re.escape(term[:-1]) + "e?"  # Magdalene / Magdalen, Socrates / Socrate
    # Inflections and name variants only. Derivations change the meaning
    # ("fish" -> "fishing", "paint" -> "painter"), so they never count as the term.
    # An agent noun plus "y" names a place or craft, not the person ("potter" -> "pottery",
    # "brewer" -> "brewery", "inventor" -> "inventory").
    suffixes = "s|es|n|ns|an|ans|ian|ians" if term.endswith(("er", "or")) else "s|es|y|n|ns|an|ans|ian|ians"
    return re.compile(rf"\b{body}(?:{suffixes})?\b", re.IGNORECASE)


def _find_hit(text: str, term: str, *, filter_names: bool, prose: bool) -> tuple[str | None, str | None]:
    """Return (excerpt, weak_reason): an excerpt for genuine evidence, else why a hit was discarded."""
    cleaned = _strip_html(text)
    if not cleaned:
        return None, None
    pattern = _term_pattern(term)
    segments = re.split(r"(?<=[.!?])\s+|\r?\n+", cleaned) if prose else [cleaned]
    weak: str | None = None
    for original in segments:
        # Topic terms are folded ASCII ("vaxholm"), so the metadata is searched folded too
        # ("Våxholm", "Hammershøi"); a short segment is still quoted as the museum wrote it.
        seg = fold_diacritics(original)
        if prose and pattern.search(seg):
            if _COMPANION_REFERENCE_RE.search(seg):
                weak = weak or "companion_reference_only"
                continue  # "like Winter elsewhere in this gallery" is not evidence about this work
            if _BIOGRAPHICAL_MENTION_RE.search(seg):
                weak = weak or "biographical_mention_only"
                continue
        for m in pattern.finditer(seg):
            if filter_names and _is_person_name_hit(seg, m.start(), m.end()):
                weak = weak or "weak_name_only_match"
                continue
            if len(seg) <= 140:
                return original.strip(), None
            lo = max(0, m.start() - 60)
            return ("..." if lo else "") + seg[lo : m.end() + 60].strip() + "...", None
    return None, weak


@dataclass(frozen=True)
class RelevanceAssessment:
    """Why an artwork does or does not belong to a topic, with metadata evidence."""

    tier: str
    strength: float
    anchor_hits: dict[str, list[str]] = field(default_factory=dict)
    related_hits: dict[str, list[str]] = field(default_factory=dict)
    generic_hits: dict[str, list[str]] = field(default_factory=dict)
    structural_hits: tuple[str, ...] = ()
    evidence: tuple[dict[str, str], ...] = ()
    reason_en: str = ""
    reason_tr: str = ""
    rejection_reason: str | None = None
    semantic: Mapping[str, Any] | None = None

    @property
    def qualified(self) -> bool:
        return self.tier in (PRIMARY, SECONDARY)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "strength": round(self.strength, 3),
            "anchor_hits": {k: list(v) for k, v in self.anchor_hits.items()},
            "related_hits": {k: list(v) for k, v in self.related_hits.items()},
            "generic_hits": {k: list(v) for k, v in self.generic_hits.items()},
            "structural_hits": list(self.structural_hits),
            "evidence": [dict(e) for e in self.evidence],
            "reason_en": self.reason_en,
            "reason_tr": self.reason_tr,
            "rejection_reason": self.rejection_reason,
            "semantic": dict(self.semantic) if self.semantic is not None else None,
        }


def _strong_fields(category: str) -> frozenset[str]:
    strong = {"title", "subjects", "main_subject"}
    if category in _ARTIST_CATEGORIES or category in _STYLE_CATEGORIES:
        strong.add("artist")
    # Style and cultural-dialogue topics are about where or how a work was made, so the
    # origin record counts. City topics are about what a work depicts: "made in
    # Amsterdam" is not "shows Amsterdam".
    if category in _STYLE_CATEGORIES or category == "cross_cultural_dialogue":
        strong.add("context")
    if category in _TECHNIQUE_CATEGORIES:
        strong.update({"medium", "classification"})
    return frozenset(strong)


def _collect_hits(
    fields: Mapping[str, list[str]],
    terms: Sequence[str],
    *,
    filter_names: bool,
    weak_reasons: list[str] | None = None,
) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
    hits: dict[str, list[str]] = {}
    evidence: list[dict[str, str]] = []
    for term in terms:
        for field_name in ("title", "main_subject", "subjects", "artist", "context", "medium", "classification",
                           "description", *DERIVED_FIELD_BASE):
            prose = DERIVED_FIELD_BASE.get(field_name, field_name) == "description"
            names = filter_names and DERIVED_FIELD_BASE.get(field_name, field_name) in {
                "title", "subjects", "description"}
            for raw in fields.get(field_name, ()):
                excerpt, weak = _find_hit(raw, term, filter_names=names, prose=prose)
                if excerpt is None:
                    if weak and weak_reasons is not None and weak not in weak_reasons:
                        weak_reasons.append(weak)
                    continue
                hits.setdefault(term, []).append(field_name)
                evidence.append({"term": term, "field": field_name, "excerpt": excerpt})
                break
    return hits, evidence


def _apply_anchor_groups(profile: TopicProfile, hits: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """Keep a compound member's hit only in fields where every member of its compound hit."""
    solo = {a for a in profile.anchor_terms if a not in profile.compound_only_anchors}
    out: dict[str, list[str]] = {}
    for term, fields in hits.items():
        if term in solo:
            out[term] = list(fields)
            continue
        kept = [
            f for f in fields
            if any(term in g and all(f in hits.get(m, []) for m in g) for g in profile.anchor_groups)
        ]
        if kept:
            out[term] = kept
    return out


# Title words that frame a work rather than name what it shows ("Still Life", "Study of").
_TITLE_FRAMING: frozenset[str] = frozenset(stem(w) for w in """
    untitled study studies sketch sketches composition fragment detail copy after series plate sheet
    page leaf album no number still life nature morte stilleven piece pair small large little
    """.split())


def _competing_title_terms(title: str, fields: Mapping[str, list[str]], profile: TopicProfile) -> list[str]:
    """Title words naming something other than the topic and not confirmed by the work's own tags.

    "Allegorical Figure Representing Geometry" tagged "fish": the title names the main
    subject, so the tag records a detail. "Vase of Flowers" tagged "flowers, vase, roses":
    every title word is confirmed by the tags, so the tags describe the main content.
    """
    topic_terms = [*profile.anchor_terms, *profile.related_terms, *profile.modifier_terms, *profile.generic_terms]
    subject_terms = [stem(t) for t in (*profile.anchor_terms, *profile.related_terms) if len(t) >= 4]
    title_tokens = _tokens(title)
    # "Moonlight Over Harbor" for a moon topic, "Evening Reader" for reading: the title
    # already points at the topic, so the tags confirm the main subject.
    if any(len(tok) >= 4 and any(tok[:4] == t[:4] for t in subject_terms) for tok in title_tokens):
        return []
    tag_tokens = {t for v in [*fields.get("subjects", []), *fields.get("main_subject", []),
                              *fields.get("derived_subjects", []), *fields.get("derived_main_subject", [])]
                  for t in _tokens(v)}
    # "Interior of St. Mark's": a dedication names the building itself, not another subject.
    dedication = {stem(m) for m in re.findall(r"\b(?:st|saint|san|santa|sant|santo|sint|ste)\.?\s+([a-z]+)",
                                                normalize_text(title))}
    out = []
    for tok in title_tokens:
        if tok in dedication:
            continue
        if tok in _STOPWORDS or tok in _TITLE_FRAMING or len(tok) < 4:
            continue
        if any(_same_term(tok, t) for t in tag_tokens) or any(_same_term(tok, stem(t)) for t in topic_terms):
            continue
        out.append(tok)
    return out


# Topics whose subject is who made a work, or how, when or where, not what it depicts.
def _depiction_topic(profile: TopicProfile) -> bool:
    return not (
        profile.structural_is_subject
        or profile.category in _ARTIST_CATEGORIES
        or profile.category in _STYLE_CATEGORIES
        or profile.category in _TECHNIQUE_CATEGORIES
        # "Ming dynasty" or an origin tag says when or where a work was made, not what it shows.
        or profile.category in {"date_range_period", "cross_cultural_dialogue"}
    )


def assess_artwork_relevance(
    artwork: Mapping[str, Any],
    topic: Mapping[str, Any] | TopicProfile,
) -> RelevanceAssessment:
    """Classify one artwork as primary, secondary, or rejected for a topic."""
    profile = topic if isinstance(topic, TopicProfile) else build_topic_profile(topic)
    fields = dict(_split_structured_and_prose_fields(artwork))
    artist_name = str(artwork.get("artist_name") or artwork.get("artist") or "").strip()
    strong = _strong_fields(profile.category)
    # The maker's name is evidence only where the maker is the topic. Elsewhere a topic
    # word in it is a surname ("Paulus Potter" for potters), never what the work shows.
    fields["artist"] = [artist_name] if artist_name and "artist" in strong else []
    filter_names = profile.category not in _ARTIST_CATEGORIES

    structural: list[str] = []
    if profile.artist:
        if not matches_artist_criteria(artist_name, profile.artist):
            return RelevanceAssessment(tier=REJECTED, strength=0.0, rejection_reason="artist_mismatch")
        structural.append(f"artist:{profile.artist}")
    if profile.exact_year is not None:
        if not matches_exact_year(artwork, profile.exact_year):
            return RelevanceAssessment(tier=REJECTED, strength=0.0, rejection_reason="exact_year_mismatch")
        structural.append(f"exact_year:{profile.exact_year}")
    if profile.year_range:
        if not matches_year_range(artwork, profile.year_range):
            return RelevanceAssessment(tier=REJECTED, strength=0.0, rejection_reason="year_range_mismatch")
        structural.append(f"year_range:{profile.year_range[0]}-{profile.year_range[1]}")

    if not profile.derivable:
        return RelevanceAssessment(
            tier=REJECTED,
            strength=0.0,
            rejection_reason="topic_has_no_verifiable_evidence_terms",
        )

    weak_reasons: list[str] = []
    anchor_hits, anchor_ev = _collect_hits(
        fields, profile.anchor_terms, filter_names=filter_names, weak_reasons=weak_reasons
    )
    related_hits, related_ev = _collect_hits(
        fields, profile.related_terms, filter_names=filter_names, weak_reasons=weak_reasons
    )
    generic_hits, _ = _collect_hits(
        {"title": fields.get("title", []), "subjects": fields.get("subjects", [])},
        profile.generic_terms,
        filter_names=False,
    )
    evidence = tuple(anchor_ev + related_ev)

    def _best(hits: Mapping[str, list[str]], allowed: frozenset[str] | None = None) -> float:
        vals = [
            FIELD_STRENGTH.get(f, 0.4)
            for fs in hits.values()
            for f in fs
            if allowed is None or f in allowed
        ]
        return max(vals) if vals else 0.0

    if profile.anchor_groups:
        partner_terms = [m for g in profile.anchor_groups for m in g if m not in profile.anchor_terms]
        partner_hits, _ = _collect_hits(fields, partner_terms, filter_names=filter_names)
        anchor_hits = _apply_anchor_groups(profile, {**partner_hits, **anchor_hits})
        anchor_hits = {t: fs for t, fs in anchor_hits.items() if t in profile.anchor_terms}
    def _strong_hits(hits: Mapping[str, list[str]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """(strong hits, strong hits backed only by secondary sources).

        A strong-field hit from a secondary source (Wikidata depicts, main subject, movement,
        or a Wikidata-imported record) counts as strong only when the holding museum's own
        record (title, tags, origin, curator text) names the same term somewhere too.
        """
        museum: dict[str, list[str]] = {}
        derived_only: dict[str, list[str]] = {}
        for term, fs in hits.items():
            kept = [f for f in fs if f in strong]
            derived = [f for f in fs if DERIVED_FIELD_BASE.get(f) in strong]
            if derived and any(f not in _DERIVED_FIELDS for f in fs):
                kept += derived
            elif derived and not kept:
                derived_only[term] = derived
            if kept:
                museum[term] = kept
        return museum, derived_only

    strong_anchor, derived_only_anchor = _strong_hits(anchor_hits)
    strong_related, derived_only_related = _strong_hits(related_hits)
    generic_title = {t for t, fs in generic_hits.items() if fs}
    # "Still Life" is one genre label, not two independent visual cues.
    if {"still", "life"} <= generic_title:
        generic_title.discard("life")

    # Main subject vs. motif: an anchor found only in depicted-content tags (museum
    # keywords, Wikidata P180, Iconclass) names a detail when the title names another subject.
    motif_only: list[str] = []
    if strong_anchor and _depiction_topic(profile) and all(
            set(fs) <= {"subjects", "derived_subjects"} for fs in strong_anchor.values()):
        motif_only = _competing_title_terms(str(artwork.get("title") or ""), fields, profile)

    tier = REJECTED
    strength = 0.0
    derived_demotion = False
    if motif_only:
        tier = SECONDARY
        strength = 0.6 * _best(strong_anchor)
    elif strong_anchor:
        tier = PRIMARY
        strength = _best(strong_anchor) + 0.1 * (len(strong_anchor) - 1) + 0.05 * len(related_hits)
    elif anchor_hits and strong_related:
        # A related term in the title confirmed by the anchor in curator prose
        # ("Winter landscape" described as snowy) is direct evidence too.
        tier = PRIMARY
        strength = 0.5 * _best(strong_related) + 0.4 * _best(anchor_hits)
    elif profile.structural_is_subject:
        # Artist, exact-year, and period topics: the structural fact is the subject.
        tier = PRIMARY
        strength = 0.8 + 0.05 * len(related_hits) + 0.05 * len(anchor_hits)
    elif derived_only_anchor:
        # The topic term is asserted only by a secondary source: explainable, never primary.
        tier = SECONDARY
        strength = 0.6 * _best(derived_only_anchor)
        derived_demotion = True
    elif strong_related or derived_only_related:
        tier = SECONDARY
        strong_any = {**derived_only_related, **strong_related}
        strength = 0.6 * _best(strong_any) + 0.05 * (len(strong_any) - 1)
    elif anchor_hits:
        tier = SECONDARY
        strength = 0.6 * _best(anchor_hits)
        # "Two Donkeys" whose curator note mentions "seaside visitors": the topic word
        # appears only in prose while the title names another subject. For a depiction
        # topic that is background context, not the subject (Phase 8 false accept).
        if not related_hits and _depiction_topic(profile):
            competing = _competing_title_terms(str(artwork.get("title") or ""), fields, profile)
            if competing:
                return RelevanceAssessment(
                    tier=REJECTED,
                    strength=0.0,
                    anchor_hits=anchor_hits,
                    related_hits=related_hits,
                    generic_hits=generic_hits,
                    structural_hits=tuple(structural),
                    evidence=evidence,
                    rejection_reason="prose_only_competing_subject:" + ",".join(competing[:3]),
                )
    elif related_hits:
        # Specific related term named only in museum prose: explainable but loose.
        tier = SECONDARY
        strength = 0.4 * _best(related_hits)
    elif len(generic_title) >= 2:
        tier = SECONDARY
        strength = 0.3

    if tier == REJECTED:
        if weak_reasons and not anchor_hits and not related_hits:
            reason = weak_reasons[0]
        elif generic_title:
            reason = "generic_cue_only:" + ",".join(sorted(generic_title))
        elif related_hits:
            reason = "related_term_in_weak_field_only"
        else:
            reason = "no_topic_evidence_in_metadata"
        return RelevanceAssessment(
            tier=REJECTED,
            strength=0.0,
            anchor_hits=anchor_hits,
            related_hits=related_hits,
            generic_hits=generic_hits,
            structural_hits=tuple(structural),
            evidence=evidence,
            rejection_reason=reason,
        )

    semantic = None
    if profile.semantics is not None:
        tier, strength, semantic, sem_reject = _apply_semantics(artwork, profile, tier, strength, anchor_hits)
        if derived_demotion and semantic is not None:
            semantic["demotions"] = ["derived_source_only", *semantic.get("demotions", [])]
        if sem_reject:
            return RelevanceAssessment(
                tier=REJECTED,
                strength=0.0,
                anchor_hits=anchor_hits,
                related_hits=related_hits,
                generic_hits=generic_hits,
                structural_hits=tuple(structural),
                evidence=evidence,
                rejection_reason=sem_reject,
                semantic=semantic,
            )

    reason_en, reason_tr = _explain(tier, profile, strong_anchor or anchor_hits,
                                    strong_related or (related_hits if not anchor_hits else {}),
                                    generic_title, structural, evidence)
    if motif_only and tier == SECONDARY:
        reason_en += (f" secondary_motif: tag only, while the title names another subject "
                      f"({', '.join(motif_only[:3])}).")
        reason_tr += (f" secondary_motif: yalnızca etikette, eser adı başka bir konuyu adlandırıyor "
                      f"({', '.join(motif_only[:3])}).")
    return RelevanceAssessment(
        tier=tier,
        strength=min(1.5, strength),
        anchor_hits=anchor_hits,
        related_hits=related_hits,
        generic_hits=generic_hits,
        structural_hits=tuple(structural),
        evidence=evidence,
        reason_en=reason_en + _semantic_note_en(semantic),
        reason_tr=reason_tr + _semantic_note_tr(semantic),
        semantic=semantic,
    )


def _apply_semantics(
    artwork: Mapping[str, Any],
    profile: TopicProfile,
    tier: str,
    strength: float,
    anchor_hits: Mapping[str, list[str]],
) -> tuple[str, float, dict[str, Any], str | None]:
    """Enforce the title's commitments: contradictions reject, weak links demote, unknowns are kept visible."""
    from src.curatorial_semantics import assess_semantics

    sem = profile.semantics
    result = assess_semantics(artwork, sem, anchor_hits=anchor_hits, title_en=profile.title_en)
    named_compound = any(
        h in profile.compound_only_anchors
        and any(h in g and all(m in sem.named_terms for m in g) for g in profile.anchor_groups)
        for h in anchor_hits
    )
    if not result["lead_subject_hit"] and named_compound:
        # A compound the curator listed as its own query ("Paris Commune") is a named
        # sub-subject of the topic, so a full compound match stands in for the lead.
        result["lead_subject_hit"] = True
    if result["contradictions"]:
        return REJECTED, 0.0, result, "semantic_mismatch:" + result["contradictions"][0]
    demotions: list[str] = []
    if tier == PRIMARY and result["qualified_variant"]:
        demotions.append(f"qualified_variant:{result['qualified_variant']}")
    if tier == PRIMARY and result.get("decorative_motif"):
        demotions.append(f"secondary_motif:{result['decorative_motif']}")
    if tier == PRIMARY and result.get("other_episode"):
        demotions.append(f"other_episode:{result['other_episode']}")
    if tier == PRIMARY and any(c["facet"] == "place" and c["status"] == "unknown" for c in result["checks"]):
        demotions.append("place_unverified")
    if tier == PRIMARY and sem.lead_enforced and not result["lead_subject_hit"]:
        demotions.append(f"lead_subject_absent:{profile.display(sem.lead_subject)}")
    # The title's promise about its subject (setting, scene, motif) is a requirement for a
    # primary work, not a ranking bonus: one topic word in a title or tag is not enough.
    if tier == PRIMARY and result.get("promise_unmet"):
        demotions.append("promise_unmet:" + ",".join(profile.display(p) for p in sem.required_promises))
    # What the work is (the topic's sense of a homonym, its genre, its work type) must be
    # verified for a primary work; a score penalty alone let unverified works lead.
    for facet in ("sense", "genre", "work_type"):
        if tier == PRIMARY and facet in result["unknowns"]:
            demotions.append(f"unverified_{facet}")
    if demotions:
        tier = SECONDARY
        strength = min(strength, 0.6)
    strength = strength * (0.9 ** len(result["unknowns"])) + 0.08 * len(result["promise_hits"])
    result["demotions"] = demotions
    return tier, strength, result, None


def _semantic_note_en(semantic: Mapping[str, Any] | None) -> str:
    if not semantic:
        return ""
    parts = []
    ok = [f"{c['facet']} {c.get('observed')}" for c in semantic.get("checks", []) if c["status"] == "satisfied"]
    if ok:
        parts.append("fits " + ", ".join(ok))
    if semantic.get("unknowns"):
        parts.append("unverified " + ", ".join(semantic["unknowns"]))
    if semantic.get("promise_hits"):
        parts.append("shows " + ", ".join(semantic["promise_hits"]))
    if semantic.get("demotions"):
        parts.append("demoted: " + ", ".join(semantic["demotions"]))
    return (" [" + "; ".join(parts) + "]") if parts else ""


def _semantic_note_tr(semantic: Mapping[str, Any] | None) -> str:
    if not semantic:
        return ""
    parts = []
    if semantic.get("unknowns"):
        parts.append("dogrulanamayan: " + ", ".join(semantic["unknowns"]))
    if semantic.get("promise_hits"):
        parts.append("baslik motifi: " + ", ".join(semantic["promise_hits"]))
    if semantic.get("demotions"):
        parts.append("ikincile dusuruldu: " + ", ".join(semantic["demotions"]))
    return (" [" + "; ".join(parts) + "]") if parts else ""


_FIELD_LABEL_EN = {
    "title": "title",
    "main_subject": "main subject record",
    "subjects": "museum subject tags",
    "artist": "artist record",
    "context": "style or origin record",
    "medium": "medium record",
    "classification": "classification",
    "description": "curator description",
    "derived_subjects": "Wikidata subject tags",
    "derived_main_subject": "Wikidata main subject",
    "derived_context": "Wikidata style or origin",
    "derived_description": "Wikidata record text",
}
_FIELD_LABEL_TR = {
    "title": "eser adı",
    "main_subject": "ana konu kaydı",
    "subjects": "müze konu etiketleri",
    "artist": "sanatçı kaydı",
    "context": "üslup veya köken kaydı",
    "medium": "teknik kaydı",
    "classification": "sınıflandırma",
    "description": "küratör açıklaması",
    "derived_subjects": "Wikidata konu etiketleri",
    "derived_main_subject": "Wikidata ana konu",
    "derived_context": "Wikidata üslup veya köken",
    "derived_description": "Wikidata kayıt metni",
}


def _explain(
    tier: str,
    profile: TopicProfile,
    anchors: Mapping[str, list[str]],
    related: Mapping[str, list[str]],
    generic_title: set[str],
    structural: Sequence[str],
    evidence: Sequence[Mapping[str, str]],
) -> tuple[str, str]:
    def _fmt(hits: Mapping[str, list[str]], labels: Mapping[str, str]) -> str:
        return "; ".join(
            f"'{profile.display(term)}' in {', '.join(dict.fromkeys(labels[f] for f in fs))}" for term, fs in list(hits.items())[:3]
        )

    tier_en = "Primary subject" if tier == PRIMARY else "Secondary link"
    tier_tr = "Birincil özne" if tier == PRIMARY else "İkincil bağlantı"
    if anchors and related:
        en = f"{tier_en}: {_fmt(anchors, _FIELD_LABEL_EN)}; related {_fmt(related, _FIELD_LABEL_EN)}"
        tr = f"{tier_tr}: {_fmt(anchors, _FIELD_LABEL_TR)}; ilgili {_fmt(related, _FIELD_LABEL_TR)}"
    elif anchors:
        en = f"{tier_en}: {_fmt(anchors, _FIELD_LABEL_EN)}"
        tr = f"{tier_tr}: {_fmt(anchors, _FIELD_LABEL_TR)}"
    elif related:
        en = f"{tier_en}: related term {_fmt(related, _FIELD_LABEL_EN)}"
        tr = f"{tier_tr}: ilgili terim {_fmt(related, _FIELD_LABEL_TR)}"
    elif structural:
        en = f"{tier_en}: meets {', '.join(structural)}"
        tr = f"{tier_tr}: {', '.join(structural)} koşulunu sağlıyor"
    else:
        cues = ", ".join(sorted(generic_title))
        en = f"{tier_en}: several visual cues in the title ({cues})"
        tr = f"{tier_tr}: eser adında birden fazla görsel ipucu ({cues})"
    if structural and (anchors or related):
        en += f"; meets {', '.join(structural)}"
        tr += f"; {', '.join(structural)} koşulu sağlanıyor"
    first = next((e for e in evidence if e.get("field") == "title"), None)
    if first is not None:
        en += f" (\"{first['excerpt'][:90]}\")"
    return en + ".", tr + "."


def required_primary_count(total: int) -> int:
    """Minimum primary works for a carousel of ``total`` works (cover included)."""
    if total <= 0:
        return 0
    return min(total, max(MIN_PRIMARY_WORKS, math.ceil(total * MIN_PRIMARY_SHARE)))


def cover_suitability(
    artwork: Mapping[str, Any],
    assessment: RelevanceAssessment,
    profile: TopicProfile | None = None,
) -> float:
    """Rank cover candidates: topical accuracy first, then story power, then image quality."""
    if assessment.tier != PRIMARY:
        return -1.0
    score = 10.0 * assessment.strength
    title_terms = [t for t, fs in assessment.anchor_hits.items() if "title" in fs]
    score += 3.0 * min(2, len(title_terms))
    # The work that names the topic's lead subject ("Socrates" before "philosophers")
    # tells the story best.
    if profile is not None and profile.anchor_terms and profile.anchor_terms[0] in title_terms:
        score += 4.0
    w = int(artwork.get("image_width") or 0)
    h = int(artwork.get("image_height") or 0)
    if min(w, h) >= 1600:
        score += 1.5
    elif min(w, h) >= 1000:
        score += 0.8
    if w and h:
        ratio = w / h
        if 0.6 <= ratio <= 1.05:  # portrait or square crops sit best in a 4:5 cover
            score += 1.0
        elif ratio > 1.8:
            score -= 1.0
    score += min(1.0, float(artwork.get("quality_score") or 70.0) / 100.0)
    return score


def _fts_term_query(terms: Sequence[str]) -> str:
    cleaned = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in terms]
    cleaned = [t for t in cleaned if len(t) >= 3]
    if not cleaned:
        return ""
    body = " OR ".join(f'"{t}"*' for t in dict.fromkeys(cleaned))
    return "{title subjects_json} : (" + body + ")"


def count_primary_archive_hits(
    profile: TopicProfile,
    conn: Any,
    *,
    publish_ready_only: bool = True,
    limit: int = 60,
) -> int:
    """Cheap estimate of works whose title or subject tags name the topic's anchors."""
    if profile.artist:
        sql = (
            "SELECT COUNT(*) FROM (SELECT 1 FROM normalized_artworks WHERE artist_name LIKE ? "
            + ("AND archive_tier = 'publish_ready' " if publish_ready_only else "")
            + "LIMIT ?)"
        )
        surname = profile.artist.split()[-1]
        return int(conn.execute(sql, [f"%{surname}%", limit]).fetchone()[0])
    query = _fts_term_query(profile.anchor_terms)
    if not query:
        return 0
    sql = (
        "SELECT COUNT(*) FROM (SELECT 1 FROM artworks_fts f JOIN normalized_artworks n "
        "ON n.canonical_id = f.canonical_id WHERE artworks_fts MATCH ? "
        "AND n.rights_state = 'verified_open_usable' AND n.work_copyright_status = 'public_domain' "
        + ("AND n.archive_tier = 'publish_ready' " if publish_ready_only else
           "AND COALESCE(n.archive_tier, 'research_only') IN ('publish_ready', 'research_only') ")
        + "LIMIT ?)"
    )
    try:
        return int(conn.execute(sql, [query, limit]).fetchone()[0])
    except Exception:
        return 0


def suggest_alternative_topics(
    topic: Mapping[str, Any],
    topic_pool: Sequence[Mapping[str, Any]],
    library_db: Any,
    *,
    required_total: int = 6,
    limit: int = 3,
    excluded_topic_ids: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Suggest pool topics (same category first) whose anchors the archive can actually supply.

    Counts are an estimate from title and subject-tag matches; a suggested topic still
    goes through the full selector and quality gate before it can become a carousel.
    """
    import sqlite3
    from pathlib import Path

    if library_db is None or not Path(library_db).is_file():
        return []
    category = str(topic.get("category") or "").strip().lower()
    skip = {str(topic.get("topic_id") or ""), *excluded_topic_ids}
    ordered = sorted(
        (t for t in topic_pool if str(t.get("topic_id") or "") not in skip),
        key=lambda t: 0 if str(t.get("category") or "").strip().lower() == category else 1,
    )
    need_primary = required_primary_count(required_total)
    out: list[dict[str, Any]] = []
    conn = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True, timeout=5.0)
    try:
        for candidate in ordered[:260]:
            profile = build_topic_profile(candidate)
            if profile.structural_is_subject and not profile.artist:
                continue  # year topics are always fillable and say little as alternatives
            if not profile.artist and profile.anchor_source != "query":
                continue  # title-only anchors are too poetic to promise a coherent carousel
            hits = count_primary_archive_hits(profile, conn, limit=max(30, required_total * 4))
            if hits >= max(required_total, need_primary * 2):
                out.append({
                    "topic_id": candidate.get("topic_id"),
                    "title_en": candidate.get("title_en"),
                    "category": candidate.get("category"),
                    "estimated_primary_candidates": hits,
                    "anchor_terms": [profile.display(t) for t in profile.anchor_terms],
                })
            if len(out) >= limit:
                break
    finally:
        conn.close()
    return out
