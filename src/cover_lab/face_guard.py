"""Cover text must not cover a face in the artwork (owner decision 2026-12-15, backlog #95).

The renderer captures the cover once with every text layer hidden (headline, meta, brand),
finds faces in that capture with Apple Vision (``tools/face_detect.swift``, compiled once
into the user cache; no network, no model download) and compares them with the text line
boxes measured in the page. A text box that reaches into the core of a face fails the cover
QA check ``text_clear_of_faces``; the renderer then tries the family's other compositions.

Faces count when Vision is reasonably sure (``MIN_CONFIDENCE``) and the face is big enough to
matter on a phone (``MIN_FACE_PX`` tall on the 1080x1350 canvas); grazing the edge of a face
box is allowed (``CORE_INSET``). Where the detector cannot run (not macOS, no ``swiftc``) the
check reports ``unavailable`` and does not block, with a warning on the QA report.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.vision_tools import run_tool

TEXT_ROLES = ("headline", "meta", "brand")
MIN_CONFIDENCE = 0.5
MIN_FACE_PX = 48
CORE_INSET = 0.2  # a text box may graze the outer 20% of the face box on every side

TEXT_BOXES_JS = """
(roles) => {
  const out = [];
  const selector = roles.map((r) => `[data-role="${r}"]`).join(",");
  for (const el of document.querySelectorAll(selector)) {
    const role = el.getAttribute("data-role");
    const style = getComputedStyle(el);
    if (style.visibility === "hidden" || style.display === "none" || Number(style.opacity) === 0) continue;
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (!node.textContent.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const b of range.getClientRects()) {
        if (b.width > 0 && b.height > 0) out.push({role, x: b.left, y: b.top, w: b.width, h: b.height});
      }
    }
  }
  return out;
}
"""
HIDE_TEXT_CSS = ", ".join(f'[data-role="{r}"], [data-role="{r}"] *' for r in TEXT_ROLES) + \
    " { visibility: hidden !important; }"
HIDE_STYLE_ID = "qa-face-guard-hide-text"
SET_HIDDEN_JS = """
([hide, css, id]) => {
  const old = document.getElementById(id);
  if (old) old.remove();
  if (hide) {
    const style = document.createElement("style");
    style.id = id;
    style.textContent = css;
    document.head.appendChild(style);
  }
}
"""


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    def inset(self, fraction: float) -> "Box":
        return Box(self.x + self.w * fraction, self.y + self.h * fraction,
                   self.w * (1 - 2 * fraction), self.h * (1 - 2 * fraction))

    def intersects(self, other: "Box") -> bool:
        return (self.x < other.x + other.w and other.x < self.x + self.w
                and self.y < other.y + other.h and other.y < self.y + self.h)


def detect_faces(image: Path) -> list[dict[str, float]] | None:
    """Vision face boxes in pixels (top-left origin), or None when the detector cannot run."""
    faces = run_tool("face_detect", image)
    if not isinstance(faces, list):
        return None
    return [f for f in faces if isinstance(f, dict)]


def evaluate_face_cover(faces: Iterable[Mapping[str, Any]] | None,
                        text_boxes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """``{"status": ..., "covered": [...]}``; status is measured, no_faces or unavailable."""
    if faces is None:
        return {"status": "unavailable", "faces": [], "covered": []}
    kept = [f for f in faces if float(f.get("confidence", 0)) >= MIN_CONFIDENCE
            and float(f.get("h", 0)) >= MIN_FACE_PX]
    if not kept:
        return {"status": "no_faces", "faces": [], "covered": []}
    covered: list[dict[str, Any]] = []
    boxes = [(str(t.get("role")), Box(float(t["x"]), float(t["y"]), float(t["w"]), float(t["h"])))
             for t in text_boxes]
    for index, face in enumerate(kept):
        core = Box(float(face["x"]), float(face["y"]), float(face["w"]), float(face["h"])).inset(CORE_INSET)
        roles = sorted({role for role, box in boxes if box.intersects(core)})
        if roles:
            covered.append({"face": index, "roles": roles})
    rounded = [{k: round(float(face[k]), 1) for k in ("x", "y", "w", "h", "confidence")} for face in kept]
    return {"status": "measured", "faces": rounded, "covered": covered}


def text_clear_of_faces(result: Mapping[str, Any] | None) -> tuple[bool, list[str]]:
    """(passed, failure roles). Unmeasured results pass; the caller records a warning."""
    if not result or result.get("status") != "measured":
        return True, []
    roles = sorted({role for item in result.get("covered") or [] for role in item.get("roles", [])})
    return not roles, roles


def probe_page(page: Any, capture_png: Path) -> dict[str, Any]:
    """Measure text boxes, capture the cover without text and check faces. Never raises."""
    try:
        text_boxes = page.evaluate(TEXT_BOXES_JS, list(TEXT_ROLES))
        page.evaluate(SET_HIDDEN_JS, [True, HIDE_TEXT_CSS, HIDE_STYLE_ID])
        page.screenshot(path=str(capture_png), type="png")
    except Exception as exc:  # pragma: no cover - defensive
        return {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"[:200], "faces": [], "covered": []}
    finally:
        try:
            page.evaluate(SET_HIDDEN_JS, [False, HIDE_TEXT_CSS, HIDE_STYLE_ID])
        except Exception:
            pass
    result = evaluate_face_cover(detect_faces(capture_png), text_boxes or [])
    result["text_boxes"] = len(text_boxes or [])
    return result
