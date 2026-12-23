"""The museum's own words about who made a work: "After Raphael" and "School of Rembrandt" are not by them.

Three museums state the doubt in a field of its own (AIC ``artist_display``, Cleveland ``creators[].qualifier``,
Met ``artistPrefix``); a name copied without it credits the master. NGA, Mia, SMK, Rijksmuseum and Walters put it
in the name we already store.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

_HEDGE = r"(?:possibly|probably|perhaps|formerly|previously)"
_LINK = (
    r"(?:attributed to|(?:cast )?after(?: an? (?:design|model|drawing|painting|print))?(?: (?:possibly|probably))?(?: by)?|"
    r"cop(?:y|ies) (?:after|of)|(?:in )?(?:the )?(?:manner|style) of|"
    r"(?:workshop|studio|atelier|school|circle|followers?|imitators?|assistants?|pupils?|forgers?)(?: of| in the manner of))"
)
_PHRASE = rf"(?:{_HEDGE} )?{_LINK}(?: or {_LINK})*"
# In front of the name, or behind it ("Domenichino, after"; "John Leech (or possibly after)").
_QUALIFIER = re.compile(rf"\b{_PHRASE}\b|^{_HEDGE}\b|,\s*attributed$", re.IGNORECASE)
_LIFE_DATES = re.compile(r"\([^()]*\d[^()]*\)|\b(?:born|active|died)\b.*$")
_TYPOS = ((re.compile(r"\bat+r?ib+uted\b", re.I), "attributed"), (re.compile(r"\bpossbily\b", re.I), "possibly"))
# Cleveland qualifiers that name a second hand, not a doubt about this one.
_NOT_A_DOUBT = frozenset({"and", "assisted by"})
_NOT_ORIGINAL = re.compile(r"\b(?:forgers?|forger(?:y|ies)|fakes?|spurious|counterfeits?)\b", re.IGNORECASE)
_REPRODUCTION = re.compile(r"\breproductions?\b", re.IGNORECASE)
# Museums whose stored name can lack the qualifier, and the field of their record that states it.
QUALIFIER_FIELD = {"aic": "artist_display", "cleveland": "creators", "met": "artistPrefix"}


def name_qualifier(text: Any) -> str:
    """The attribution phrase in a maker line or a stored name, or ""."""
    line = " ".join(_LIFE_DATES.sub(" ", str(text or "")).split())
    for pattern, right in _TYPOS:
        line = pattern.sub(right, line)
    match = _QUALIFIER.search(line)
    return match.group(0).strip(" ,").lower() if match else ""


def museum_qualifier(museum: str, record: Mapping[str, Any] | None) -> str | None:
    """How the museum limits its attribution ("after", "school of"); "" when it does not.

    None when the stored record cannot tell: there is none, it was fetched without that field, or it comes from
    Cleveland's open-access CSV, which leaves the qualifier out.
    """
    if museum not in QUALIFIER_FIELD:
        return ""
    if not isinstance(record, Mapping) or QUALIFIER_FIELD[museum] not in record:
        return None
    if museum == "aic":
        return name_qualifier(str(record.get("artist_display") or "").split("\n")[0])
    if museum == "met":
        return name_qualifier(f"{str(record.get('artistPrefix') or '').strip()} X").removesuffix(" x")
    creators = [c for c in record.get("creators") or [] if isinstance(c, Mapping)]
    if not creators:
        return ""
    if "qualifier" not in creators[0]:
        return None
    qualifier = " ".join(str(creators[0]["qualifier"] or "").split()).lower()
    return "" if qualifier in _NOT_A_DOUBT else qualifier


def qualified_name(name: str, qualifier: str | None) -> str:
    """The name as it may be credited: "After Raphael". A name that already says so stays as it is."""
    if not qualifier or not name or name_qualifier(name) or name.lower().startswith(("unknown", "unidentified", "anonymous")):
        return name
    qualifier = "attributed to" if qualifier == "attributed" else qualifier
    return f"{qualifier[0].upper()}{qualifier[1:]} {name}"


def is_not_original(row: Mapping[str, Any]) -> bool:
    """True when the museum calls the work a forgery or a reproduction, in the maker, title or classification."""
    artist, title, kind = (str(row.get(k) or "") for k in ("artist_name", "title", "classification"))
    return bool(_NOT_ORIGINAL.search(f"{artist} | {title} | {kind}") or _REPRODUCTION.search(kind)
                or _REPRODUCTION.match(title))


def names_a_forger(name: Any) -> bool:
    return bool(_NOT_ORIGINAL.search(str(name or "")))


def attribution_gaps(row: Mapping[str, Any], record: Mapping[str, Any] | None) -> list[str]:
    """Why a work must not go out under its stored maker: empty when the name says what the museum says."""
    gaps = ["not_an_original"] if is_not_original(row) else []
    qualifier = museum_qualifier(str(row.get("museum_code") or "").lower(), record)
    name = str(row.get("artist_name") or "")
    if qualifier is None:
        gaps.append("attribution_unchecked")
    elif qualified_name(name, qualifier) != name:
        gaps.append(f"attribution_lost:{qualifier}")
    return gaps
