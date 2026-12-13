"""Diacritic folding shared by every name, place and subject comparison.

Unicode NFKD splits most accented letters into a base letter and a combining mark
("é" -> "e" + U+0301), so dropping the marks folds them. A few Latin letters are
separate letters, not accented ones, and NFKD leaves them whole: "ø", "æ", "œ", "ß",
"ł", "đ", "ð", "þ" and the dotless "ı". Without an explicit transliteration they are
dropped by ASCII-only normalisers, which splits "Hammershøi" into "hammersh i" and
breaks every match against the spelling "Hammershoi". The table below is the general
Latin transliteration of those letters; it holds no names.
"""

from __future__ import annotations

import unicodedata

_NON_DECOMPOSING: dict[str, str] = {
    "ø": "o", "Ø": "O",
    "æ": "ae", "Æ": "Ae",
    "œ": "oe", "Œ": "Oe",
    "ß": "ss", "ẞ": "SS",
    "ł": "l", "Ł": "L",
    "đ": "d", "Đ": "D",
    "ð": "d", "Ð": "D",
    "þ": "th", "Þ": "Th",
    "ı": "i",
    "ħ": "h", "Ħ": "H",
    "ŧ": "t", "Ŧ": "T",
}
_TRANSLATE = str.maketrans(_NON_DECOMPOSING)


def fold_diacritics(text: object) -> str:
    """Fold accents and non-decomposing Latin letters to ASCII letters; keep case and the rest."""
    raw = str(text or "")
    if raw.isascii():
        return raw
    nfkd = unicodedata.normalize("NFKD", raw.translate(_TRANSLATE))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))
