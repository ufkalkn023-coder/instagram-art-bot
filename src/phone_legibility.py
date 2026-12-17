"""Phone legibility: can the slide's text still be read when the slide is phone sized? (#25)

Owner decision 2026-12-15 (backlog #25, after the signature-band problem). Each rendered
slide is shrunk and read back with Apple Vision text recognition (``tools/ocr_text.swift``).
A text block counts as readable when at least ``MIN_WORD_SHARE`` of its words (3+ letters or
digits, accents folded) come back; in words of 4+ characters one misread letter is allowed.

Two widths, measured on 15 recent Studio packages (378 text lines): at 360 px Vision reads 72%
of the lines, at 540 px 95%. Blocking every line at 360 px would reject most slides, so:

* the main text (the largest font on the slide, the headline on a cover) must be readable at
  ``MAIN_WIDTH`` = 360 px, a phone screen at one pixel per point;
* every other text block must be readable at ``ALL_WIDTH`` = 540 px;
* every block's 360 px result is kept in the report, so small text stays visible.

Where Vision cannot run the result is ``unavailable`` and nothing is blocked.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from PIL import Image

from src.text_folding import fold_diacritics
from src.vision_tools import run_tool

MAIN_WIDTH = 360
ALL_WIDTH = 540
MIN_WORD_SHARE = 0.8
# Turns tried, in order, when upright OCR misses a block: text reading bottom to top, then top to bottom.
ROTATIONS = (270, 90)
_WORD = re.compile(r"[a-z0-9]+")


def words(text: object) -> list[str]:
    return [w for w in _WORD.findall(fold_diacritics(str(text or "")).casefold()) if len(w) >= 3]


def read_at_width(image: Image.Image, width: int) -> set[str] | None:
    """Words Vision reads in ``image`` shrunk to ``width`` px, or None when OCR cannot run."""
    small = image.convert("RGB").resize((width, max(1, round(image.height * width / image.width))),
                                        Image.Resampling.LANCZOS)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "phone.png"
        small.save(path)
        lines = run_tool("ocr_text", path)
    if not isinstance(lines, list):
        return None
    return set(words(" ".join(str(line) for line in lines)))


def _one_edit(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` differ by at most one substitution, insertion or deletion."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _seen(word: str, seen: set[str]) -> bool:
    # One misread letter in a word of 4+ characters ("leit" for "left" in a tight display serif)
    # is an OCR slip, not text a reader cannot make out.
    return word in seen or (len(word) >= 4 and any(_one_edit(word, s) for s in seen))


def _readable(block_words: list[str], seen: set[str]) -> bool:
    return sum(_seen(w, seen) for w in block_words) >= MIN_WORD_SHARE * len(block_words)


def _read_any_orientation(image: Image.Image, width: int, needed: list[list[str]]) -> set[str] | None:
    """Words read upright at ``width``, plus the image turned 90 and 270 degrees when needed.

    Vision reads horizontal lines, so a rotated headline (Cover Lab ``sg_vertical_axis``)
    comes back only now and then from the upright image (2026-12-17: about half the renders
    of one Meckenem cover failed although the text is clear). The turned image is shrunk at
    the same scale as the upright one, so the text is no larger than on the phone screen.
    """
    seen = read_at_width(image, width)
    if seen is None:
        return None
    for angle in ROTATIONS:
        if all(_readable(block, seen) for block in needed):
            break
        turned = image.rotate(angle, expand=True)
        seen |= read_at_width(turned, round(turned.width * width / image.width)) or set()
    return seen


def check_image(image_path: Path, blocks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """``blocks``: ``{"text", "size", "main"?}``; the largest ``size`` is main unless one is marked.

    Returns ``{"status", "passed", "main_unreadable", "unreadable", "small_at_360"}``.
    """
    items = [{"text": str(b.get("text") or ""), "size": float(b.get("size") or 0), "main": bool(b.get("main"))}
             for b in blocks]
    items = [b for b in items if words(b["text"])]
    if not items:
        return {"status": "no_text", "passed": True, "main_unreadable": [], "unreadable": [], "small_at_360": []}
    if not any(b["main"] for b in items):
        top = max(b["size"] for b in items)
        for b in items:
            b["main"] = b["size"] == top
    with Image.open(image_path) as im:
        image = im.convert("RGB")
    at_main = _read_any_orientation(image, MAIN_WIDTH, [words(b["text"]) for b in items if b["main"]])
    at_all = (_read_any_orientation(image, ALL_WIDTH, [words(b["text"]) for b in items])
              if at_main is not None else None)
    if at_main is None or at_all is None:
        return {"status": "unavailable", "passed": True, "main_unreadable": [], "unreadable": [], "small_at_360": []}
    main_bad = [b["text"][:60] for b in items if b["main"] and not _readable(words(b["text"]), at_main)]
    all_bad = [b["text"][:60] for b in items if not _readable(words(b["text"]), at_all)]
    small = [b["text"][:60] for b in items if not b["main"] and not _readable(words(b["text"]), at_main)]
    return {"status": "measured", "passed": not main_bad and not all_bad,
            "main_unreadable": main_bad, "unreadable": all_bad, "small_at_360": small}


def failure_codes(result: Mapping[str, Any] | None) -> list[str]:
    if not result or result.get("status") != "measured":
        return []
    codes = []
    if result.get("main_unreadable"):
        codes.append(f"phone_main_text_unreadable_at_{MAIN_WIDTH}px")
    if result.get("unreadable"):
        codes.append(f"phone_text_unreadable_at_{ALL_WIDTH}px")
    return codes


COVER_TEXT_JS = """
() => {
  const out = [];
  for (const el of document.querySelectorAll('[data-role="headline"], [data-role="meta"]')) {
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) < 0.05) continue;
    const text = (el.innerText || "").trim();
    if (!text) continue;
    const role = el.getAttribute("data-role");
    out.push({text, size: parseFloat(cs.fontSize) || 0, main: role === "headline"});
  }
  return out;
}
"""


def check_cover_page(page: Any, png: Path) -> dict[str, Any]:
    """Cover check from the rendered page: headline is main, meta lines are the rest. Never raises."""
    try:
        blocks = page.evaluate(COVER_TEXT_JS) or []
        return check_image(png, blocks)
    except Exception as exc:  # pragma: no cover - defensive
        return {"status": "unavailable", "passed": True, "error": f"{type(exc).__name__}: {exc}"[:200],
                "main_unreadable": [], "unreadable": [], "small_at_360": []}


def slide_blocks(texts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Inner slide probe texts (``t``, ``fs``, ``deco``) as blocks; decorative text is left out."""
    return [{"text": t.get("t"), "size": t.get("fs")} for t in texts if not t.get("deco")]
