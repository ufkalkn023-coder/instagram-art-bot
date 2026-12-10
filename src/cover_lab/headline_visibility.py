"""Pixel-truth headline visibility (occlusion) measurement for Cover Lab renders.

Layered compositions deliberately stack art planes or subject cutouts above parts of the
headline. DOM geometry (getBoundingClientRect) ignores z-order and cutout alpha, so it cannot
tell whether a word is actually readable. This module measures it from rendered pixels:

  (a) normal render                     (b) headline + knockout mirrors hidden
  (c) occluders hidden                  (d) occluders + headline hidden

Per headline word, ``visible_ink = |a - b|`` counts the headline pixels that survive in the
final image, and ``reference_ink = |c - d|`` counts the pixels the same word paints when
nothing sits above it. ``visible_ratio = visible_ink / reference_ink`` (clamped to 1) is the
share of the word that is really on screen. Background contrast is held constant between the
two pairs, so the ratio isolates occlusion from ordinary low-contrast text.

Occluding layers opt in with ``data-occluder="carve"`` (may be locally masked away from
content words during repair, e.g. a subject cutout) or ``data-occluder="solid"`` (must stay
intact, e.g. a framed art plane). Pages without occluders skip the probe entirely.
"""

from __future__ import annotations

import io
import re
from typing import Any

import numpy as np
from PIL import Image

# Words that may be covered for depth effect without hurting comprehension.
HEADLINE_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "of", "and", "in", "on", "at", "to", "for", "by", "with", "or",
        "as", "from", "into", "its", "is", "be", "&",
    }
)

# Calibrated on 27 real layered_typography renders (13 local museum artworks x sandwich and
# bridge compositions, three headlines) plus the Veronese Annunciation, unrepaired:
#   acceptable depth (subject cresting over letter bottoms, bridge art-plane tuck):
#     word >= 0.82, min letter slice >= 0.68, whole headline >= 0.88
#   unreadable (judged on the PNGs): word <= 0.49 or a letter erased (slice <= 0.37,
#     e.g. "DOORWAYS" at word 0.69 but slice 0.0), whole headline <= 0.78
# Thresholds sit inside those gaps.
MIN_CONTENT_WORD_VISIBLE_RATIO = 0.6
MIN_CONTENT_LETTER_VISIBLE_RATIO = 0.5
MIN_HEADLINE_VISIBLE_RATIO = 0.8
# Owner decision 2026-12-10: every headline word (stopwords included) and the brand mark must
# keep each letter at least this visible; below it the cover is blocked. Sits under the 0.68
# slice floor of the acceptable depth renders above and over the 0.37 erased-letter ceiling.
MIN_LETTER_VISIBLE_RATIO = 0.6

# A pixel counts as headline ink when any RGB channel differs by more than this between the
# with-headline and without-headline captures (filters grain/antialias noise).
INK_DIFF_THRESHOLD = 28
# Words painting fewer reference ink pixels than this (e.g. lone punctuation) are not scored.
MIN_REFERENCE_INK_PX = 40
WORD_BOX_PAD_PX = 4

_STRIP_RE = re.compile(r"^[^\w&]+|[^\w&]+$", re.UNICODE)


def normalize_word(token: str) -> str:
    return _STRIP_RE.sub("", (token or "").strip()).lower()


def is_content_word(token: str) -> bool:
    norm = normalize_word(token)
    if not norm or not any(ch.isalpha() for ch in norm):
        return False
    return norm not in HEADLINE_STOPWORDS


def decode_png(png: bytes | Image.Image | np.ndarray) -> np.ndarray:
    if isinstance(png, np.ndarray):
        return png.astype(np.int16, copy=False)
    if isinstance(png, Image.Image):
        return np.asarray(png.convert("RGB"), dtype=np.int16)
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"), dtype=np.int16)


def _ink_mask(with_text: np.ndarray, without_text: np.ndarray) -> np.ndarray:
    return np.abs(with_text - without_text).max(axis=2) > INK_DIFF_THRESHOLD


def _min_letter_slice_ratio(visible: np.ndarray, reference: np.ndarray, text: str) -> float | None:
    """Lowest visible ratio across letter-width vertical slices of one word.

    A whole-word ratio can stay high while one or two letters are fully erased ("DOORWAYS"
    reading as "ORWAYS"). Slicing the word box into as many columns as it has letters
    catches that, while a subject cresting over the lower part of every letter (the classic
    depth look) keeps each slice partly visible.
    """
    letters = sum(1 for ch in text if ch.isalnum())
    width = reference.shape[1]
    if letters < 2 or width < letters * 4:
        return None
    edges = np.linspace(0, width, letters + 1).astype(int)
    ratios: list[float] = []
    for a, b in zip(edges[:-1], edges[1:]):
        ref = int(reference[:, a:b].sum())
        if ref < MIN_REFERENCE_INK_PX // 2:
            continue
        ratios.append(min(1.0, int(visible[:, a:b].sum()) / ref))
    return round(min(ratios), 3) if ratios else None


def score_word_visibility(
    *,
    segments: list[dict[str, Any]],
    clear_words: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score per-word visible ratios.

    Each segment is one headline node under an occluder: ``clip`` (canvas-space capture
    rect), ``words`` (canvas-space boxes x0/y0/x1/y1) and four RGB arrays or PNG bytes:
    ``normal``, ``no_headline``, ``no_occluders``, ``bare``. ``clear_words`` are words whose
    node no occluder paints above (z-order hit test); they score 1.0 without captures.
    """
    scored: list[dict[str, Any]] = []
    total_vis = 0
    total_ref = 0
    content_vis = 0
    content_ref = 0

    for seg in segments:
        visible = _ink_mask(decode_png(seg["normal"]), decode_png(seg["no_headline"]))
        reference = _ink_mask(decode_png(seg["no_occluders"]), decode_png(seg["bare"]))
        h, w = visible.shape
        cx, cy = float(seg["clip"]["x"]), float(seg["clip"]["y"])
        for word in seg["words"]:
            x0 = int(max(0, np.floor(word["x0"] - cx - WORD_BOX_PAD_PX)))
            y0 = int(max(0, np.floor(word["y0"] - cy - WORD_BOX_PAD_PX)))
            x1 = int(min(w, np.ceil(word["x1"] - cx + WORD_BOX_PAD_PX)))
            y1 = int(min(h, np.ceil(word["y1"] - cy + WORD_BOX_PAD_PX)))
            content = is_content_word(word["text"])
            entry: dict[str, Any] = {
                "text": word["text"],
                "content_word": content,
                "box": [round(float(word[k]), 1) for k in ("x0", "y0", "x1", "y1")],
                "node": word.get("node", 0),
                "measured": True,
            }
            vis_px = int(visible[y0:y1, x0:x1].sum()) if x1 > x0 and y1 > y0 else 0
            ref_px = int(reference[y0:y1, x0:x1].sum()) if x1 > x0 and y1 > y0 else 0
            entry["visible_ink_px"] = vis_px
            entry["reference_ink_px"] = ref_px
            if ref_px < MIN_REFERENCE_INK_PX:
                entry["visible_ratio"] = None
            else:
                entry["visible_ratio"] = round(min(1.0, vis_px / ref_px), 3)
                entry["min_letter_ratio"] = _min_letter_slice_ratio(
                    visible[y0:y1, x0:x1], reference[y0:y1, x0:x1], word["text"]
                )
                total_vis += min(vis_px, ref_px)
                total_ref += ref_px
                if content:
                    content_vis += min(vis_px, ref_px)
                    content_ref += ref_px
            scored.append(entry)

    # Clear words count toward the whole-headline ratio as fully visible, weighted by an ink
    # estimate (box area x mean ink density of the measured words).
    measured_area = sum(
        max(0.0, (e["box"][2] - e["box"][0]) * (e["box"][3] - e["box"][1]))
        for e in scored
        if e.get("visible_ratio") is not None
    )
    density = (total_ref / measured_area) if measured_area > 0 else 0.0
    for word in clear_words or []:
        est = int(max(0.0, (word["x1"] - word["x0"]) * (word["y1"] - word["y0"])) * density)
        total_vis += est
        total_ref += est
        scored.append(
            {
                "text": word["text"],
                "content_word": is_content_word(word["text"]),
                "box": [round(float(word[k]), 1) for k in ("x0", "y0", "x1", "y1")],
                "node": word.get("node", 0),
                "measured": False,
                "visible_ratio": 1.0,
            }
        )

    # Ratios come from measured words only; clear (non-overlapped) words are reported but never
    # allowed to stand in for a measurement.
    content_ratios = [
        e["visible_ratio"]
        for e in scored
        if e["content_word"] and e.get("measured") and e["visible_ratio"] is not None
    ]
    measured_content = [e for e in scored if e["content_word"] and e.get("measured")]
    if measured_content and not content_ratios:
        # Occluded content words were captured but none produced usable reference ink:
        # the measurement is degenerate, so it must not default to "fully visible".
        return {
            "status": "probe_error",
            "error": "no usable reference ink for occludable content words",
            "words": scored,
        }
    return {
        "status": "measured",
        "words": scored,
        "headline_visible_ratio": round(total_vis / total_ref, 3) if total_ref else 1.0,
        "content_visible_ratio": round(content_vis / content_ref, 3) if content_ref else 1.0,
        "min_content_word_ratio": round(min(content_ratios), 3) if content_ratios else 1.0,
    }


def evaluate_headline_visibility(
    visibility: dict[str, Any] | None,
    *,
    min_word_ratio: float = MIN_CONTENT_WORD_VISIBLE_RATIO,
    min_headline_ratio: float = MIN_HEADLINE_VISIBLE_RATIO,
    min_letter_ratio: float = MIN_CONTENT_LETTER_VISIBLE_RATIO,
) -> tuple[bool, list[str]]:
    """Return (passed, occluded_content_words).

    Pages without occluders (or without headline words) pass; a probe error fails closed so
    an unmeasurable layered cover never ships on trust.
    """
    if not visibility:
        return True, []
    status = visibility.get("status")
    if status == "probe_error":
        return False, [f"probe_error:{visibility.get('error', '')}"]
    if status != "measured":
        return True, []
    blocked: list[str] = []
    for w in visibility.get("words", []):
        if w.get("visible_ratio") is None:
            continue
        letter = w.get("min_letter_ratio")
        if letter is None and sum(ch.isalnum() for ch in str(w.get("text") or "")) <= 1:
            letter = w["visible_ratio"]  # a one-letter word is its own letter
        if w.get("content_word") and float(w["visible_ratio"]) < min_word_ratio:
            blocked.append(f"{w['text']}={w['visible_ratio']}")
        elif letter is not None and float(letter) < max(min_letter_ratio, MIN_LETTER_VISIBLE_RATIO):
            blocked.append(f"{w['text']}:letter={letter}")
    overall = float(visibility.get("headline_visible_ratio", 1.0))
    passed = not blocked and overall >= min_headline_ratio
    if not passed and not blocked:
        blocked = [f"headline={overall}"]
    return passed, blocked


def score_brand_marks(marks: list[dict[str, Any]]) -> dict[str, Any]:
    """Score brand-mark legibility from four captures per mark.

    ``normal`` / ``no_brand`` give the ink the mark really adds to the final image;
    ``reference`` / ``reference_bare`` paint the same glyphs black on white with every other
    layer hidden. Contrast is deliberately NOT held constant: a mark that melts into a bright
    window is as unreadable as one under a cutout.
    """
    scored: list[dict[str, Any]] = []
    for mark in marks:
        visible = _ink_mask(decode_png(mark["normal"]), decode_png(mark["no_brand"]))
        reference = _ink_mask(decode_png(mark["reference"]), decode_png(mark["reference_bare"]))
        vis_px, ref_px = int(visible.sum()), int(reference.sum())
        entry: dict[str, Any] = {"text": mark["text"], "clip": mark["clip"],
                                 "visible_ink_px": vis_px, "reference_ink_px": ref_px}
        if ref_px < MIN_REFERENCE_INK_PX:
            entry["visible_ratio"] = None
        else:
            # Overlap only: ink the mark adds outside its own glyphs (e.g. a shadow) never counts.
            entry["visible_ratio"] = round(min(1.0, int((visible & reference).sum()) / ref_px), 3)
            entry["min_letter_ratio"] = _min_letter_slice_ratio(visible & reference, reference, mark["text"])
        scored.append(entry)
    return {"status": "measured", "marks": scored}


def evaluate_brand_legibility(
    probe: dict[str, Any] | None, *, min_letter_ratio: float = MIN_LETTER_VISIBLE_RATIO
) -> tuple[bool, list[str]]:
    """Return (passed, failures) for the brand mark; probe errors fail closed."""
    if not probe:
        return True, []
    status = probe.get("status")
    if status == "probe_error":
        return False, [f"probe_error:{probe.get('error', '')}"]
    if status != "measured":
        return True, []
    failures: list[str] = []
    for mark in probe.get("marks", []):
        ratio = mark.get("visible_ratio")
        if ratio is None:
            continue
        letter = mark.get("min_letter_ratio")
        letter = float(ratio) if letter is None else float(letter)
        if letter < min_letter_ratio:
            failures.append(f"{mark['text']}:letter={round(letter, 3)}")
    return not failures, failures


def subject_alpha_on_canvas(
    foreground_rgba: Image.Image,
    *,
    canvas_size: tuple[int, int],
    object_position: tuple[float, float],
) -> np.ndarray:
    """Map an RGBA cutout drawn with ``object-fit: cover`` to a canvas-space alpha array."""
    cw, ch = canvas_size
    w, h = foreground_rgba.size
    scale = max(cw / w, ch / h)
    sw, sh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    alpha = foreground_rgba.getchannel("A").resize((sw, sh), Image.Resampling.BILINEAR)
    ox = int(round((cw - sw) * object_position[0]))
    oy = int(round((ch - sh) * object_position[1]))
    canvas = Image.new("L", (cw, ch), 0)
    canvas.paste(alpha, (ox, oy))
    return np.asarray(canvas, dtype=np.float32) / 255.0


def plan_headline_shift(
    *,
    visibility: dict[str, Any],
    subject_alpha: np.ndarray,
    shift_nodes: list[dict[str, Any]],
    step_px: int = 6,
    max_predicted_occlusion: float = 0.2,
) -> dict[str, Any] | None:
    """Pick a vertical offset for shiftable headline blocks with the least subject overlap.

    Only content words count; stopwords may stay tucked behind the subject. Returns
    ``{"node": idx, "dy": px, "predicted_max_occlusion": f}`` or None when no offset inside
    the block's allowed range clears the content words.
    """
    words = visibility.get("words", [])
    best: dict[str, Any] | None = None
    h, w = subject_alpha.shape
    solid = subject_alpha >= 0.5
    for node in shift_nodes:
        idx = int(node["node"])
        content = [wd for wd in words if wd.get("node") == idx and wd.get("content_word")]
        if not content:
            continue
        lo, hi = int(node["min_dy"]), int(node["max_dy"])
        if hi < lo:
            continue
        candidates = sorted(set(list(range(lo, hi + 1, step_px)) + [0, hi]), key=abs)
        for dy in candidates:
            if not lo <= dy <= hi:
                continue
            worst = 0.0
            for wd in content:
                x0, y0, x1, y1 = wd["box"]
                xa, xb = max(0, int(x0)), min(w, int(x1))
                ya, yb = max(0, int(y0 + dy)), min(h, int(y1 + dy))
                if xb <= xa or yb <= ya:
                    continue
                worst = max(worst, float(solid[ya:yb, xa:xb].mean()))
            if best is None or worst < best["predicted_max_occlusion"] - 1e-6:
                best = {"node": idx, "dy": int(dy), "predicted_max_occlusion": round(worst, 3)}
    if best is None or best["dy"] == 0 or best["predicted_max_occlusion"] > max_predicted_occlusion:
        return None
    return best
