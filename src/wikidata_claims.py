"""Museum and date of a Wikidata painting, chosen from the item's own statements.

Both library importers used to flatten the statements first: the museum was whichever collection a query
walked first (or the first name in the alphabet) and the date was the first four digits of a timestamp.
That showed "Ophelia" at the National Gallery (it lists two collections, National Gallery and Tate) and
turned "17th century" into "1700". Rank, qualifiers and precision are what tell those apart, so they are
read here and nowhere else.

Museum (``choose_museum``): of the collection statements (P195),

1. deprecated ones, ended ones (an end time, also an unknown one) and collections that only record where a
   work passed through are dropped; preferred ones win;
2. if several are left, the one the current location (P276) belongs to;
3. then a museum over the state collection, agency or foundation that owns the work;
4. otherwise the choice is marked ``ambiguous``: Wikidata does not say. (Start times do not settle it: the
   City of Amsterdam's loans to the Rijksmuseum carry a later start at the Amsterdam Museum.)

Date (``choose_date``): as firm as the statements are: '1650', 'c. 1650', '1626-1628', '1650s',
'17th century' or '' when they say nothing usable or contradict each other.

A wrong value that Wikidata itself states cannot be seen from here; ``KNOWN_DATES`` holds the ones found.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.rights_policy import is_non_commercial_source

ENTITY_API = "https://www.wikidata.org/w/api.php"
# Polite and descriptive, without personal details (Wikimedia User-Agent policy asks for a descriptive agent).
USER_AGENT = "ArtfolioLibraryBot/1.0 (museum metadata check; batched MediaWiki API reads)"
BATCH = 50          # wbgetentities limit per request
PARENT_DEPTH = 3    # a room is part of a wing, which is part of a museum

# Names shown for collections whose own label is ambiguous, a department, or not the name in use.
MUSEUM_NAMES: dict[str, str] = {
    "Q160112": "Museo del Prado",
    "Q51252": "Uffizi Gallery",
    "Q3044768": "Musée du Louvre",   # Department of Paintings of the Louvre
    "Q19675": "Musée du Louvre",
    "Q23402": "Musée d'Orsay",
    "Q180788": "National Gallery, London",
    "Q132783": "State Hermitage Museum",
    "Q221092": "Mauritshuis",
    "Q95569": "Kunsthistorisches Museum",
    "Q303139": "Belvedere, Vienna",
    "Q812285": "Bavarian State Painting Collections",
    "Q154568": "Alte Pinakothek",
    "Q165631": "Gemäldegalerie, Berlin",
    "Q338330": "Gallerie dell'Accademia",
    "Q150066": "Pinacoteca di Brera",
    "Q841506": "Galleria Borghese",
    "Q29286": "Palazzo Pitti",
    "Q224124": "Van Gogh Museum",
    "Q190804": "Rijksmuseum",
    "Q194626": "Kunstmuseum Basel",
    "Q685038": "Kunsthaus Zürich",
    "Q183334": "State Tretyakov Gallery",
    "Q4872": "Pushkin State Museum of Fine Arts",
    "Q2051997": "National Galleries of Scotland",
    "Q1327919": "The Wallace Collection",
    "Q430682": "Tate",               # the institution; Tate Britain is Q195436
    "Q49133": "Museum of Fine Arts, Boston",
    "Q510324": "Philadelphia Museum of Art",
    "Q176251": "Museo Thyssen-Bornemisza",
    "Q861252": "Museu Nacional d'Art de Catalunya",
    "Q842858": "Nationalmuseum, Stockholm",
    "Q1132918": "Nasjonalmuseet, Oslo",
    "Q754507": "Ateneum Art Museum",
    "Q820892": "Petit Palais",
    "Q726781": "Musée de l'Orangerie",
    "Q682827": "The Frick Collection",
    "Q511": "Musée des Beaux-Arts de Lyon",
    "Q169542": "Kunsthalle Hamburg",
    "Q82941": "Museu de Arte de São Paulo",
    "Q1848918": "Museo Nacional de Bellas Artes, Buenos Aires",
}
# Collections that only record where a painting passed through (wartime collecting points, the planned Linz
# museum, looted art, the Mauerbach holding auctioned in 1996) or who sold it. They are never shown as the
# museum; a painting with only such collections is skipped.
PROVENANCE_ONLY = ("führermuseum", "collecting point", "sonderauftrag linz", "mauerbach",
                   "hermann göring collection", "degenerate art", "kunsthandel", "johnny van haeften")
_MUSEUM_WORDS = ("museum", "gallery", "gallerie", "galleria", "galerie", "museo", "musée", "musee", "museu",
                 "kunsthalle", "kunsthaus", "pinakothek", "pinacoteca", "louvre", "hermitage", "institute of art")
_LEGAL_STATUS = "récupération"   # Musées Nationaux Récupération: looted art in French state care, not a museum
_OWNER_WORDS = ("collection", "agency", "foundation", "stichting", "dienst", "instituut", "heirs", "federal republic", "bequest", "trust", "ministry")


# Dates Wikidata states wrongly, with the date on the work itself.
KNOWN_DATES: dict[str, str] = {
    "Q544315": "1668",   # Vermeer, The Astronomer: inscribed MDCLXVIII; Wikidata says 1664 (read 2026-12-19)
    "Q11092366": "1739",   # Boucher, Le Déjeuner (Louvre RF 926): signed and dated 1739; Wikidata says 173
}


@dataclass(frozen=True)
class Place:
    """A collection or location item: its label and the institutions it belongs to (P361, P749)."""

    qid: str
    label: str
    parents: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return MUSEUM_NAMES.get(self.qid) or self.label


@dataclass(frozen=True)
class MuseumChoice:
    qid: str
    name: str
    reason: str                     # only | location | museum_over_owner | ambiguous
    others: tuple[str, ...] = ()    # current collections that lost


# ----------------------------------------------------------------------------- statements

def _statements(claims: Mapping[str, Any], prop: str) -> list[Mapping[str, Any]]:
    """Statements of ``prop`` with a value, without the deprecated ones."""
    return [s for s in claims.get(prop) or [] if s.get("rank") != "deprecated" and _value(s.get("mainsnak"))]


def _best_rank(statements: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [s for s in statements if s.get("rank") == "preferred"] or list(statements)


def _value(snak: Mapping[str, Any] | None) -> Mapping[str, Any]:
    value = ((snak or {}).get("datavalue") or {}).get("value")
    return value if isinstance(value, Mapping) else {}


def _target(statement: Mapping[str, Any]) -> str:
    return str(_value(statement.get("mainsnak")).get("id") or "")


def _qualifiers(statement: Mapping[str, Any], prop: str) -> list[Mapping[str, Any]]:
    return list((statement.get("qualifiers") or {}).get(prop) or [])


def _current(statement: Mapping[str, Any]) -> bool:
    """An end time (P582) of any kind, also "unknown value", closes the statement."""
    return not _qualifiers(statement, "P582")


def _year(value: Mapping[str, Any]) -> int | None:
    match = re.match(r"\+0*(\d{1,4})-", str(value.get("time") or ""))
    return int(match.group(1)) if match and int(match.group(1)) else None


# ----------------------------------------------------------------------------- museum

def _ancestors(qid: str, places: Mapping[str, Place]) -> set[str]:
    seen, level = {qid}, {qid}
    for _ in range(PARENT_DEPTH):
        level = {p for q in level if q in places for p in places[q].parents} - seen
        seen |= level
    return seen


def related(a: str, b: str, places: Mapping[str, Place]) -> bool:
    """The same institution, or one is part of the other."""
    return a in _ancestors(b, places) or b in _ancestors(a, places)


def _same_museum(a: str, b: str, places: Mapping[str, Place]) -> bool:
    """Both belong to one museum: a department and a room of the Louvre."""
    return any(kind(places[q]) == 0 for q in _ancestors(a, places) & _ancestors(b, places) if q in places)


def kind(place: Place) -> int:
    """0: a museum, 1: cannot tell, 2: a holding that owns works rather than shows them."""
    name = place.name.lower()
    if _LEGAL_STATUS in name:
        return 2
    if place.qid in MUSEUM_NAMES or any(w in name for w in _MUSEUM_WORDS):
        return 0
    return 2 if any(w in name for w in _OWNER_WORDS) else 1


def current_collections(claims: Mapping[str, Any], places: Mapping[str, Place]) -> list[Mapping[str, Any]]:
    """The best-ranked collection statements that hold today, one per collection."""
    held = [s for s in _statements(claims, "P195")
            if _current(s) and (place := places.get(_target(s))) and place.name
            and not any(k in place.name.lower() for k in PROVENANCE_ONLY)]
    return list({_target(s): s for s in _best_rank(held)}.values())


def located_at(claims: Mapping[str, Any]) -> list[str]:
    """Items of the best-ranked locations (P276) that hold today."""
    return [_target(s) for s in _best_rank([s for s in _statements(claims, "P276") if _current(s)])]


def choose_museum(claims: Mapping[str, Any], places: Mapping[str, Place]) -> MuseumChoice | None:
    """The museum to show for an item, or ``None`` when no current collection is stated."""
    held = current_collections(claims, places)
    everyone = [_target(s) for s in held]

    def chosen(reason: str) -> MuseumChoice:
        qid = min((_target(s) for s in held), key=lambda q: (kind(places[q]), places[q].name))
        return MuseumChoice(qid, places[qid].name, reason, tuple(q for q in everyone if q != qid))

    if not held:
        return None
    if len(held) == 1:
        return chosen("only")
    located = located_at(claims)
    for same in (lambda a, b: a == b, lambda a, b: related(a, b, places), lambda a, b: _same_museum(a, b, places)):
        match = [s for s in held if any(same(_target(s), at) for at in located)]
        if len(match) == 1:
            held = match
            return chosen("location")
    best = min(kind(places[_target(s)]) for s in held)
    museums = [s for s in held if kind(places[_target(s)]) == best]
    if len(museums) == 1:
        held = museums
        return chosen("museum_over_owner")
    return chosen("ambiguous")


# ----------------------------------------------------------------------------- date

def _bound(statement: Mapping[str, Any], props: Sequence[str], pick: Callable[..., int]) -> int | None:
    years = [_year(_value(q)) for p in props for q in _qualifiers(statement, p)
             if int(_value(q).get("precision") or 0) >= 9]
    return pick(y for y in years if y) if any(years) else None


def _span(statement: Mapping[str, Any]) -> tuple[int, int, str] | None:
    """(first year, last year, label); the label is empty when the years themselves are stated."""
    value = _value(statement.get("mainsnak"))
    year, level = _year(value), int(value.get("precision") or 0)
    if year is None:
        return None
    earliest, latest = _bound(statement, ("P1319", "P580"), min), _bound(statement, ("P1326", "P582"), max)
    if level >= 9:
        return min(year, earliest or year), max(year, latest or year), ""
    if earliest and latest:
        return min(earliest, latest), max(earliest, latest), ""
    if level == 8:
        return year // 10 * 10, year // 10 * 10 + 9, f"{year // 10 * 10}s"
    if level == 7:
        century = (year + 99) // 100
        suffix = "th" if 10 < century % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(century % 10, "th")
        return (century - 1) * 100 + 1, century * 100, f"{century}{suffix} century"
    return None


def choose_date(claims: Mapping[str, Any]) -> str:
    """The date as firmly as the item states it (module docstring lists the forms)."""
    spans = [(span, s) for s in _best_rank(_statements(claims, "P571")) if (span := _span(s))]
    if not spans:
        return ""
    years = [(span, s) for span, s in spans if not span[2]]
    vague = [span for span, _ in spans if span[2]]
    if years:
        low, high = min(span[0] for span, _ in years), max(span[1] for span, _ in years)
        if any(v[1] < low or v[0] > high for v in vague):
            return ""   # "1650" and "18th century" contradict each other
        circa = any(_qualifiers(s, "P1480") for _, s in years)
        return ("c. " if circa else "") + (str(low) if low == high else f"{low}-{high}")
    narrowest = min(vague, key=lambda v: v[1] - v[0])
    # A decade may start a year before the century it belongs to (the 1700s decade and 1701).
    return narrowest[2] if all(v[0] <= narrowest[1] and narrowest[0] <= v[1] for v in vague) else ""


def date_of(qid: str, claims: Mapping[str, Any]) -> str:
    return KNOWN_DATES.get(qid) or choose_date(claims)


# ----------------------------------------------------------------------------- reading

Ask = Callable[[Mapping[str, str]], Mapping[str, Any]]   # request parameters -> wbgetentities answer


def _entities(qids: Iterable[str], ask: Ask, props: str) -> dict[str, Mapping[str, Any]]:
    unique, out = list(dict.fromkeys(q for q in qids if q)), {}
    for start in range(0, len(unique), BATCH):
        answer = ask({"action": "wbgetentities", "format": "json", "props": props, "languages": "en|mul",
                      "ids": "|".join(unique[start:start + BATCH])})
        out.update({q: e for q, e in (answer.get("entities") or {}).items() if "missing" not in e})
    return out


def read_claims(qids: Iterable[str], ask: Ask) -> dict[str, Mapping[str, Any]]:
    """qid -> statements. Deleted items are left out; a merged item answers under the id asked for."""
    return {q: e.get("claims") or {} for q, e in _entities(qids, ask, "claims").items()}


def read_places(claims: Iterable[Mapping[str, Any]], ask: Ask, places: MutableMapping[str, Place]) -> None:
    """Add every collection and location the statements name, and what those are part of, to ``places``."""
    wanted = {_target(s) for c in claims for p in ("P195", "P276") for s in _statements(c, p)}
    for _ in range(PARENT_DEPTH + 1):
        wanted = {q for q in wanted if q and q not in places}
        if not wanted:
            return
        found = _entities(sorted(wanted), ask, "labels|claims")
        for qid in wanted:
            entity = found.get(qid) or {}
            labels, claims_ = entity.get("labels") or {}, entity.get("claims") or {}
            parents = tuple(dict.fromkeys(_target(s) for p in ("P361", "P749")
                                          for s in _statements(claims_, p) if _current(s)))
            label = str((labels.get("en") or labels.get("mul") or {}).get("value") or "")
            places[qid] = Place(qid, label, parents)
        wanted = {p for q in wanted for p in places[q].parents}


def never_published(choice: MuseumChoice, places: Mapping[str, Place]) -> str:
    """The name of a current collection whose images are never published (Mauritshuis, V&A), also when another
    museum was chosen: the rights rules read the museum's name, so choosing the other would hide it."""
    names = (places[q].name for q in (choice.qid, *choice.others))
    return next((name for name in names if is_non_commercial_source(name)), "")


def museums_and_dates(qids: Iterable[str], ask: Ask, places: MutableMapping[str, Place]
                      ) -> dict[str, tuple[MuseumChoice, str]]:
    """qid -> (museum, date) for an importer. Items without a current museum, and items where Wikidata does
    not say which of several collections holds the work, are left out: a wrong museum is shown to viewers.
    So are works also held by a museum whose images are never published."""
    claims = read_claims(qids, ask)
    read_places(claims.values(), ask, places)
    chosen = {q: choose_museum(c, places) for q, c in claims.items()}
    return {q: (choice, date_of(q, claims[q])) for q, choice in chosen.items()
            if choice and choice.reason != "ambiguous" and not never_published(choice, places)}
