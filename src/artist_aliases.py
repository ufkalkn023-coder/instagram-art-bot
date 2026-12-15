"""Single source of artist name forms for the editorial gate and the selector.

Museums credit the same painter in several ways ("Rembrandt Harmensz. van Rijn",
"Domenikos Theotokopoulos", "Tiziano Vecellio"), while topics and headlines use the name
viewers know ("Rembrandt", "El Greco", "Titian"). Two lists per artist:

- ``name_forms``: full names a museum record may carry; used to match artworks. Never a
  bare surname shared by other painters ("Turner", "Brueghel").
- ``known_as``: short names a cover headline may use; used only for title alignment.

Added 2026-12-09 (launch-prep follow-up). Extend the table, never special-case callers.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from src.museum_pool import normalize_artist_name


@dataclass(frozen=True)
class ArtistAlias:
    canonical: str
    name_forms: tuple[str, ...] = ()
    known_as: tuple[str, ...] = ()


ARTIST_ALIASES: tuple[ArtistAlias, ...] = (
    ArtistAlias("Rembrandt van Rijn",
                ("Rembrandt", "Rembrandt Harmensz. van Rijn", "Rembrandt Harmenszoon van Rijn"),
                ("Rembrandt",)),
    ArtistAlias("El Greco", ("Domenikos Theotokopoulos", "Doménikos Theotokópoulos"), ("El Greco", "Greco")),
    ArtistAlias("Anthony van Dyck", ("Antoon van Dyck", "Anton van Dyck", "Sir Anthony van Dyck"), ("Van Dyck",)),
    ArtistAlias("Caravaggio", ("Michelangelo Merisi da Caravaggio", "Michelangelo Merisi"), ("Caravaggio",)),
    ArtistAlias("Titian", ("Tiziano Vecellio", "Tiziano Vecelli"), ("Titian",)),
    ArtistAlias("Raphael", ("Raffaello Sanzio", "Raffaello Santi", "Raphael Sanzio"), ("Raphael",)),
    ArtistAlias("Tintoretto", ("Jacopo Tintoretto", "Jacopo Robusti"), ("Tintoretto",)),
    ArtistAlias("Pieter Bruegel the Elder", ("Pieter Brueghel the Elder",), ("Bruegel", "Brueghel")),
    ArtistAlias("J. M. W. Turner", ("Joseph Mallord William Turner",), ("Turner",)),
    ArtistAlias("Canaletto", ("Giovanni Antonio Canal",), ("Canaletto",)),
    ArtistAlias("Paolo Veronese", ("Paolo Caliari",), ("Veronese",)),
    ArtistAlias("Hans Holbein the Younger", (), ("Holbein",)),
    ArtistAlias("Lucas Cranach the Elder", (), ("Cranach",)),
    ArtistAlias("Diego Velazquez", ("Diego Rodriguez de Silva y Velazquez",), ("Velazquez",)),
    ArtistAlias("Francisco de Goya", ("Francisco Goya", "Francisco de Goya y Lucientes",
                                      "Francisco José de Goya y Lucientes"), ("Goya",)),
    # Art name and family name of one ukiyo-e painter (backlog #298 artist check).
    ArtistAlias("Chōbunsai Eishi", ("Hosoda Eishi",), ("Eishi",)),
)

# Tokens that never serve as a surname, and suffixes that name a different artist.
_NON_SURNAME_TOKENS = frozenset({"the", "elder", "younger", "ii", "iii", "iv", "jr", "sr"})
GENERATION_TOKENS = frozenset({"ii", "iii", "iv"})


@lru_cache(maxsize=1)
def _index() -> dict[str, ArtistAlias]:
    index: dict[str, ArtistAlias] = {}
    for entry in ARTIST_ALIASES:
        for name in (entry.canonical, *entry.name_forms, *entry.known_as):
            index.setdefault(normalize_artist_name(name), entry)
    return index


def artist_alias(name: str) -> ArtistAlias | None:
    return _index().get(normalize_artist_name(name))


def artist_name_forms(name: str) -> tuple[str, ...]:
    """The required name plus every full name form of the same artist (for matching works)."""
    entry = artist_alias(name)
    forms = (name,) if entry is None else (name, entry.canonical, *entry.name_forms)
    return tuple(dict.fromkeys(forms))


def artist_headline_terms(name: str) -> tuple[str, ...]:
    """Lower-case names a headline may use for this artist: known-as names plus the surname."""
    entry = artist_alias(name)
    terms = [n.lower() for n in (entry.known_as if entry else ())]
    tokens = [t for t in str(name or "").split() if t.lower().strip(".,") not in _NON_SURNAME_TOKENS]
    if tokens:
        terms.append(tokens[-1].lower())
    return tuple(dict.fromkeys(t for t in terms if t))
