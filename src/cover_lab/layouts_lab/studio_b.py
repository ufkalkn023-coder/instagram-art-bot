"""Phase 6.1 prototype studio B: narrative and editorial montage cover engines.

Territory: the painting tells its own story on the cover. Details are read in sequence
(film strip, comic panels, storyboard), the whole work answers a detail, fragments of the
same painting are cut, torn, woven or re-registered, and art-book / magazine objects
(masthead, belly band, page curl, gatefold, tipped-in plate) frame it.

Every engine derives its geometry from ``ctx.ar``, the focal point and the copy length; see
``layouts_lab/__init__.py`` for the shared contract.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from src.cover_lab.layouts_editorial import (
    EditorialContext,
    W,
    H,
    _display_rule,
    base_css,
    detail_box,
    esc,
    fit_box,
    hl_attrs,
    luminance,
    mix,
    muted,
    readable_field,
    saturation,
    sorted_swatches,
    word_groups,
)

_LIGHT = "#FAF7F0"
_DARK = "#111214"
_FILM = "#141210"
_PAPER = "#F6F2E9"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


_CONDENSED = {"Bebas Neue", "Anton", "Barlow Condensed", "Oswald"}
_WIDE = {"Archivo Black", "Unbounded", "Syne", "Young Serif"}


def _fill(ctx: EditorialContext, width: float, lines: int, cap: int, min_px: int = 58, text: str | None = None) -> int:
    """Start size that makes the headline fill ``lines`` lines of ``width``; the shared
    Chromium auto-fit then only shrinks it (height, line count) instead of us guessing small."""
    fam = ctx.typo.display_family
    em = 0.43 if fam in _CONDENSED else (0.64 if fam in _WIDE else 0.5)
    if ctx.typo.display_uppercase and fam not in _CONDENSED:
        em += 0.08
    n = max(4, len(text if text is not None else ctx.hl))
    return int(max(min_px, min(cap, width * lines / (n * em)) * ctx.font_scale))


def _story_box(ctx: EditorialContext) -> tuple[float, float, float, float]:
    """The box a narrative device should point at: in a portrait the highest salient detail
    near the figure's axis (the head), otherwise the detail nearest the focal point."""
    fx, fy = ctx.profile.focal_xy
    boxes = [detail_box(ctx.profile, i) for i in range(4)]
    if 0.6 <= ctx.ar <= 0.95 and str(getattr(ctx.profile, "orientation", "")) == "portrait":
        axis = [b for b in boxes if abs((b[0] + b[2]) / 2 - fx) < 0.25]
        if axis:
            return min(axis, key=lambda b: (b[1] + b[3]) / 2)
    return min(boxes, key=lambda b: ((b[0] + b[2]) / 2 - fx) ** 2 + ((b[1] + b[3]) / 2 - fy) ** 2)


def _cover_geom(ar: float, bw: float, bh: float, pt: tuple[float, float], target: tuple[float, float]) -> tuple[float, float, float, float]:
    dw = max(bw, bh * ar)
    dh = dw / ar
    left = min(0.0, max(bw - dw, target[0] * bw - pt[0] * dw))
    top = min(0.0, max(bh - dh, target[1] * bh - pt[1] * dh))
    return left, top, dw, dh


# ---------------------------------------------------------------------------
# 1. Film strip: four details on a 35mm strip lead the eye to the full frame
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. Comic panels: a page of panels, details first, the whole as the big panel
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. Detail as the cover, the whole work as the answer key
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. Clean window: a sepia print with one registered window of true colour
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Marginal gloss: details sit in the margin level with where they occur, like glosses
# ---------------------------------------------------------------------------


def _spread(centres: list[float], size: float, lo: float, hi: float, gap: float = 14.0) -> list[float]:
    """Positions (top/left edges) as close as possible to ``centres`` without overlapping."""
    order = sorted(range(len(centres)), key=lambda i: centres[i])
    pos = [0.0] * len(centres)
    cur = lo
    for i in order:
        pos[i] = max(cur, min(hi - size, centres[i] - size / 2))
        cur = pos[i] + size + gap
    overflow = cur - gap - hi
    if overflow > 0:  # push the stack back up
        for i in order:
            pos[i] -= overflow
    return pos


# ---------------------------------------------------------------------------
# 6. Masthead: magazine hierarchy, ARTFOLIO as the masthead tucked behind the subject
# ---------------------------------------------------------------------------


def _tone_dark(ctx: EditorialContext) -> bool:
    """True when the painting reads dark enough for light type on a dark scrim."""
    key = str(getattr(ctx.profile, "tonal_key", "") or "")
    if key == "high_key":
        return False
    sw = sorted_swatches(ctx)
    mean = sum(luminance(s) for s in sw) / max(1, len(sw))
    return key in ("chiaroscuro", "low_key") or mean < 0.55


def _uri_path(uri: str) -> str:
    from urllib.parse import unquote, urlparse

    return unquote(urlparse(uri).path)


def _alpha_cover(ctx: EditorialContext, box_w: float, box_h: float, region: tuple[float, float, float, float], place: tuple[float, float, float] | None = None) -> float:
    """Share of a canvas region (x0, y0, x1, y1 px) covered by the subject cutout when the
    cutout is drawn with object-fit:cover at the focal object-position in a box_w x box_h box."""
    uri = ctx.assets.foreground_uri
    if not uri:
        return 1.0
    try:
        from PIL import Image

        with Image.open(_uri_path(uri)) as im:
            alpha = im.convert("RGBA").getchannel("A")
            iw, ih = alpha.size
            scale = max(box_w / iw, box_h / ih)
            fx, fy = ctx.profile.focal_xy
            off_x = (box_w - iw * scale) * fx
            off_y = (box_h - ih * scale) * fy
            if place is not None:  # explicit (left, top, width) placement of the cut-out
                scale = place[2] / iw
                off_x, off_y = place[0], place[1]
            x0, y0, x1, y1 = region
            crop = (
                max(0, int((x0 - off_x) / scale)), max(0, int((y0 - off_y) / scale)),
                min(iw, int((x1 - off_x) / scale)), min(ih, int((y1 - off_y) / scale)),
            )
            if crop[2] <= crop[0] or crop[3] <= crop[1]:
                return 0.0
            part = alpha.crop(crop)
            hist = part.histogram()
            covered = sum(hist[128:])
            return covered / max(1, part.size[0] * part.size[1])
    except Exception:  # noqa: BLE001 - a missing or odd cutout just disables the depth trick
        return 1.0


# ---------------------------------------------------------------------------
# 7. Rebus: details set inline between the words, the whole work as the figure
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Cut open: one scissor cut away from the subject, the headline in the opening
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. Torn reveal: the cover paper is torn open over the painting's focal area
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 10. Zoom nest: nested windows zoom continuously into the focal point
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 11. Page curl: the painted cover peels back at one corner onto the story page
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 12. Open altarpiece: the work as a centre panel, grisaille wings opened in perspective
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. Leporello: the work printed on an accordion-fold sheet, folds avoid the subject
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 14. Cascade: two details then the whole, dealt like prints, growing as they land
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 15. Belly band: an art-book cover wrapped by a printed paper band carrying the headline
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 16. Word fills: the headline's letters are cut from four details of the work
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 17. Photo weave: colour and sepia prints of the work, cut in strips and woven
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 18. Storyboard: three widescreen shots tilt down (or pan across) the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 19. Lantern slide: the work as a glass lecture slide on a lightbox, label as headline
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 20. Diagonal two scales: the whole above a slanted seam, its detail below, headline on it
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Round 2 helpers: salience measured on the real pixels, painting-derived tones
# ---------------------------------------------------------------------------

_ENERGY_CACHE: dict[str, Any] = {}


def _energy(ctx: EditorialContext) -> Any:
    """Normalised detail-energy map of the work (edges plus a little colour), ~160 px wide."""
    path = _uri_path(ctx.assets.main_uri)
    if path in _ENERGY_CACHE:
        return _ENERGY_CACHE[path]
    try:
        import numpy as np
        from PIL import Image

        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((160, 160))
            a = np.asarray(im, dtype=np.float32) / 255.0
        g = 0.2126 * a[:, :, 0] + 0.7152 * a[:, :, 1] + 0.0722 * a[:, :, 2]
        gx = np.abs(np.diff(g, axis=1, prepend=g[:, :1]))
        gy = np.abs(np.diff(g, axis=0, prepend=g[:1, :]))
        sat = a.max(axis=2) - a.min(axis=2)
        e = gx + gy + 0.12 * sat
        k = np.ones((3, 3), dtype=np.float32) / 9.0
        pad = np.pad(e, 1, mode="edge")
        e = sum(pad[i:i + e.shape[0], j:j + e.shape[1]] * k[i, j] for i in range(3) for j in range(3))
        e = e / (float(e.mean()) + 1e-6)
    except Exception:  # noqa: BLE001 - no pixels, no salience: callers fall back to the profile
        e = None
    _ENERGY_CACHE[path] = e
    return e


def _box_mean(e: Any, box: tuple[float, float, float, float]) -> float:
    h, w = e.shape
    x0, y0, x1, y1 = box
    a, b = int(max(0, x0 * w)), int(min(w, max(x0 * w + 1, x1 * w)))
    c, d = int(max(0, y0 * h)), int(min(h, max(y0 * h + 1, y1 * h)))
    return float(e[c:d, a:b].mean()) if b > a and d > c else 0.0


def _iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / max(1e-6, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def _is_portrait(ctx: EditorialContext) -> bool:
    return 0.6 <= ctx.ar <= 0.95 and str(getattr(ctx.profile, "orientation", "")) == "portrait"


def _pick_details(ctx: EditorialContext, n: int, size: float = 0.26, exclude: tuple = (), sigma: float = 0.26) -> list[tuple[float, float, float, float]]:
    """Up to ``n`` pixel-square detail boxes on the subject: high detail energy, close to the
    focal point (so roundel frames and silk mounts lose), away from the outer border and
    from ``exclude`` boxes, not overlapping each other."""
    sx = min(0.6, size / math.sqrt(ctx.ar))
    sy = min(0.6, size * math.sqrt(ctx.ar))
    fx, fy = ctx.profile.focal_xy
    e = _energy(ctx)
    if e is None:
        return [detail_box(ctx.profile, i) for i in range(n)]
    cands = []
    steps = 26
    for i in range(steps + 1):
        cx = sx / 2 + (1 - sx) * i / steps
        for j in range(steps + 1):
            cy = sy / 2 + (1 - sy) * j / steps
            box = (cx - sx / 2, cy - sy / 2, cx + sx / 2, cy + sy / 2)
            if any(_iou(box, ex) > 0.08 for ex in exclude):
                continue
            score = _box_mean(e, box) * math.exp(-((cx - fx) ** 2 + (cy - fy) ** 2) / (sigma ** 2))
            if min(box[0], box[1], 1 - box[2], 1 - box[3]) < 0.05:
                score *= 0.55  # mounts, frames and margins hug the border
            cands.append((score, box))
    cands.sort(key=lambda t: -t[0])
    picked: list[tuple[float, float, float, float]] = []
    for _, box in cands:
        if all(_iou(box, q) < 0.1 for q in picked):
            picked.append(box)
        if len(picked) >= n:
            break
    return picked or [detail_box(ctx.profile, 0)]


def _region_around(ctx: EditorialContext, box: tuple[float, float, float, float], aspect: float, grow: float = 1.25) -> tuple[float, float, float, float]:
    """A region centred on ``box`` with pixel aspect ``aspect`` (w/h), kept inside the work."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    wn = min(1.0, (box[2] - box[0]) * grow)
    hn = ctx.ar * wn / aspect
    if hn > 1.0:
        hn = 1.0
        wn = aspect * hn / ctx.ar
    x0 = min(1 - wn, max(0.0, cx - wn / 2))
    y0 = min(1 - hn, max(0.0, cy - hn / 2))
    return (x0, y0, x0 + wn, y0 + hn)


def _bg_style(box: tuple[float, float, float, float]) -> str:
    """background-size/position showing a normalised region of the work in any element."""
    x0, y0, x1, y1 = box
    bw, bh = max(0.02, x1 - x0), max(0.02, y1 - y0)
    px = 0.0 if bw >= 0.999 else x0 / (1 - bw) * 100
    py = 0.0 if bh >= 0.999 else y0 / (1 - bh) * 100
    return f"background-size:{100 / bw:.2f}% {100 / bh:.2f}%;background-position:{px:.2f}% {py:.2f}%;background-repeat:no-repeat;"


def _dark_tone(ctx: EditorialContext) -> tuple[str, str]:
    """A deep field taken from the painting's own darkest pigment, with readable ink."""
    return readable_field(mix(sorted_swatches(ctx)[0], "#000000", 0.35), 78)


def _paint_accent(ctx: EditorialContext) -> tuple[str, str]:
    """The painting's most telling pigment as a small readable field (tags, numbers)."""
    sw = sorted_swatches(ctx)
    best = max(sw, key=lambda s: saturation(s) * (0.4 + luminance(s)))
    return readable_field(best, 66)


_CREAM, _CREAM_INK, _CREAM_MUTED = "#F2ECDF", "#17140F", "#4A443C"


# ---------------------------------------------------------------------------
# Detail, then the answer (round 2)
# ---------------------------------------------------------------------------


def nm_detail_answer(ctx: EditorialContext) -> tuple[str, str]:
    m, pad = 48, 36
    box = _story_box(ctx) if _is_portrait(ctx) else _pick_details(ctx, 1, 0.24)[0]
    long_hl = len(ctx.hl) > 34
    card_h = 500 if long_hl else 460
    card_y = H - m - card_h
    # The detail fills the cover; its centre sits in the open area above the card.
    wn = min(0.6, (box[2] - box[0]) * 1.35)
    dw = max(W / wn, H * ctx.ar)
    dh = dw / ctx.ar
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    left = min(0.0, max(W - dw, W / 2 - cx * dw))
    top = min(0.0, max(H - dh, card_y * 0.52 - cy * dh))
    vx0, vx1 = -left / dw, (W - left) / dw
    vy0, vy1 = -top / dh, (card_y - top) / dh
    zoom = dw / W if ctx.ar <= W / H else dw / (H * ctx.ar)
    tw, th = fit_box(ctx.ar, 380, card_h - 2 * pad - 40)
    hl_left = pad + tw + 40
    hl_w = W - 2 * m - pad - hl_left
    size = _fill(ctx, hl_w, 3, 108)
    css = base_css(ctx) + f"""
    .detail {{ position:absolute; inset:0; overflow:hidden; z-index:1; }}
    .detail img {{ position:absolute; left:{left:.1f}px; top:{top:.1f}px; width:{dw:.1f}px; height:{dh:.1f}px; max-width:none; display:block; }}
    .tab {{ position:absolute; top:56px; background:{_CREAM}; padding:12px 18px 11px; z-index:20; }}
    .tab.l {{ left:{m}px; }} .tab.r {{ right:{m}px; color:{_CREAM_INK}; font-size:20px; }}
    .brand {{ position:static; color:{_CREAM_INK}; }}
    .card {{ position:absolute; left:{m}px; right:{m}px; top:{card_y}px; height:{card_h}px; background:{_CREAM}; z-index:10; box-shadow:0 20px 50px rgba(0,0,0,0.30); }}
    .key {{ position:absolute; left:{pad}px; top:{pad + 36}px; width:{tw}px; height:{th}px; overflow:hidden; }}
    .key img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    .mark {{ position:absolute; left:{vx0 * tw:.1f}px; top:{vy0 * th:.1f}px; width:{(vx1 - vx0) * tw:.1f}px; height:{(vy1 - vy0) * th:.1f}px; border:3px solid {_LIGHT}; box-shadow:0 0 0 3px {_DARK}; z-index:3; }}
    .keylab {{ position:absolute; left:{pad}px; top:{pad - 4}px; color:{_CREAM_MUTED}; font-size:19px; }}
    .hl-zone {{ position:absolute; left:{hl_left}px; width:{hl_w}px; top:{pad - 4}px; height:{card_h - 2 * pad - 84}px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em', color=_CREAM_INK)} }}
    .cap {{ position:absolute; left:{hl_left}px; width:{hl_w}px; bottom:{pad - 6}px; border-top:2px solid {_CREAM_INK}; padding-top:12px; color:{_CREAM_MUTED}; font-size:19px; }}
    """
    body = f"""
    <figure class="detail"><img src="{ctx.assets.main_uri}" alt=""/></figure>
    <div class="tab l"><span class="brand" data-role="brand">ARTFOLIO</span></div>
    <div class="tab r mono" data-role="meta">DETAIL {zoom:.1f}X</div>
    <section class="card">
      <div class="keylab mono">THE WHOLE WORK</div>
      <figure class="key"><img src="{ctx.assets.main_uri}" alt=""/><i class="mark"></i></figure>
      <div class="hl-zone"><h1 class="hl" {hl_attrs(4, 58)}>{esc(ctx.hl)}</h1></div>
      <div class="cap meta" data-role="meta">{esc(ctx.credit)}<br/>{esc(ctx.museum)}</div>
    </section>
    """
    return css, body


# ---------------------------------------------------------------------------
# Marginal gloss (round 2)
# ---------------------------------------------------------------------------


def nm_marginal_gloss(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    m = 64
    hl_top = 128
    hl_h = 196 if len(ctx.hl) <= 30 else 240
    top = hl_top + hl_h + 36
    line = p.ink
    num_bg, num_ink = _paint_accent(ctx)
    if _is_portrait(ctx):
        face = _story_box(ctx)
        boxes = [face] + _pick_details(ctx, 3, 0.2, exclude=(face,), sigma=0.34)
    else:
        boxes = _pick_details(ctx, 4, 0.2, sigma=0.32)
    while len(boxes) < 4:
        boxes.append(detail_box(ctx.profile, len(boxes)))
    tiles, leads, marks = [], [], []
    nt = 44
    if ctx.ar < 0.9:
        aw, ah = fit_box(ctx.ar, 560 if ctx.ar >= 0.6 else 640, H - top - 110)
        ax, ay = m, top
        col_l = ax + aw + 50
        col_w = W - m - col_l
        th = min(220.0, (ah - 3 * 14) / 4)
        cys = [ay + (b[1] + b[3]) / 2 * ah for b in boxes]
        tops = _spread(cys, th, ay, ay + ah)
        for i, b in enumerate(boxes):
            reg = _region_around(ctx, b, (col_w - nt - 12) / th, 1.15)
            tw, tth = int(col_w - nt - 12), int(th)
            tx, ty = col_l + nt + 12, tops[i]
            bx1, bcy = ax + b[2] * aw, cys[i]
            leads.append(f'<polyline points="{bx1:.1f},{bcy:.1f} {col_l - 16:.1f},{bcy:.1f} {col_l:.1f},{ty + tth / 2:.1f} {tx:.1f},{ty + tth / 2:.1f}" />')
            tiles.append(f'<div class="tile" style="left:{tx:.0f}px;top:{ty:.0f}px;width:{tw}px;height:{tth}px;background-image:url(\'{ctx.assets.main_uri}\');{_bg_style(reg)}"></div>'
                         f'<div class="num" style="left:{col_l:.0f}px;top:{ty + tth / 2 - nt / 2:.0f}px">{i + 1}</div>')
            marks.append((b, ax, ay, aw, ah))
    else:
        aw, ah = fit_box(ctx.ar, W - 2 * m, H - top - 110 - 270)
        ax, ay = (W - aw) // 2, top
        row_t = ay + ah + 60
        tw_max = (W - 2 * m - 3 * 16) / 4
        cxs = [ax + (b[0] + b[2]) / 2 * aw for b in boxes]
        lefts = _spread(cxs, tw_max, m, W - m, 16)
        tth = 170
        for i, b in enumerate(boxes):
            reg = _region_around(ctx, b, tw_max / tth, 1.15)
            tx = lefts[i]
            by1, bcx = ay + b[3] * ah, cxs[i]
            leads.append(f'<polyline points="{bcx:.1f},{by1:.1f} {bcx:.1f},{ay + ah + 16:.1f} {tx + tw_max / 2:.1f},{row_t - 30:.1f} {tx + tw_max / 2:.1f},{row_t:.1f}" />')
            tiles.append(f'<div class="tile" style="left:{tx:.0f}px;top:{row_t:.0f}px;width:{tw_max:.0f}px;height:{tth}px;background-image:url(\'{ctx.assets.main_uri}\');{_bg_style(reg)}"></div>'
                         f'<div class="num" style="left:{tx:.0f}px;top:{row_t + tth - nt:.0f}px">{i + 1}</div>')
            marks.append((b, ax, ay, aw, ah))
    rects = "".join(
        f'<rect x="{ax_ + b[0] * aw_:.1f}" y="{ay_ + b[1] * ah_:.1f}" width="{(b[2] - b[0]) * aw_:.1f}" height="{(b[3] - b[1]) * ah_:.1f}" />'
        for b, ax_, ay_, aw_, ah_ in marks
    )
    size = _fill(ctx, W - 2 * m, 2 if hl_h < 220 else 3, 140)
    css = base_css(ctx) + f"""
    .brand {{ top:60px; left:{m}px; color:{p.ink}; }}
    .kick {{ position:absolute; top:60px; right:{m}px; color:{p.muted_ink}; font-size:19px; }}
    .hl-zone {{ position:absolute; left:{m}px; right:{m}px; top:{hl_top}px; height:{hl_h}px; overflow:hidden; z-index:10; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.015em')} }}
    .whole {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:4; }}
    .whole img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    svg.gl {{ position:absolute; left:0; top:0; z-index:6; }}
    svg.gl polyline {{ fill:none; stroke:{line}; stroke-width:3; }}
    svg.gl rect {{ fill:none; stroke:{_LIGHT}; stroke-width:3; stroke-dasharray:10 6; filter:drop-shadow(0 0 2px rgba(0,0,0,0.8)); }}
    .tile {{ position:absolute; overflow:hidden; z-index:7; box-shadow:0 6px 16px rgba(0,0,0,0.22); }}
    .num {{ position:absolute; width:{nt}px; height:{nt}px; background:{num_bg}; color:{num_ink}; text-align:center; line-height:{nt}px; font-family:"Inter", sans-serif; font-weight:700; z-index:8; font-size:24px; }}
    .cap {{ position:absolute; left:{m}px; right:{m}px; bottom:50px; display:flex; justify-content:space-between; gap:24px; color:{p.muted_ink}; border-top:2px solid {p.ink}; padding-top:12px; z-index:10; font-size:19px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">FOUR GLOSSES</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    <figure class="whole"><img src="{ctx.assets.main_uri}" alt=""/></figure>
    <svg class="gl" width="{W}" height="{H}" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg">{rects}{''.join(leads)}</svg>
    {''.join(tiles)}
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Masthead (round 2): the cover lines sit on a field taken from the painting
# ---------------------------------------------------------------------------


def nm_masthead(ctx: EditorialContext) -> tuple[str, str]:
    dark = _tone_dark(ctx)
    if dark:
        field, ink = _dark_tone(ctx)
        shade = "0,0,0"
    else:
        field, ink = readable_field(mix(sorted_swatches(ctx)[-1], "#FFFFFF", 0.3), 78)
        shade = "250,247,240"
    fr, fg_, fb = (int(field[i:i + 2], 16) for i in (1, 3, 5))
    ib = 960  # the painting box; the cover lines get their own field below it
    mast_top, mast_h = 80, 150
    dw = max(W, ib * ctx.ar)
    dh = dw / ctx.ar
    fx, fy = ctx.profile.focal_xy
    left = min(0.0, max(W - dw, W / 2 - fx * dw))
    if _is_portrait(ctx):
        head_top = _story_box(ctx)[1]
        top = min(0.0, max(ib - dh, -(head_top - 0.03) * dh))  # the head stays in, tucked under the masthead
    else:
        top = min(0.0, max(ib - dh, ib * 0.5 - fy * dh))
    place = f"position:absolute;left:{left:.1f}px;top:{top:.1f}px;width:{dw:.1f}px;height:{dh:.1f}px;max-width:none;display:block;"
    fg_ok = bool(ctx.assets.foreground_uri) and ctx.assets.foreground_confidence >= 0.35 and 0.55 <= ctx.ar <= 1.0
    if fg_ok:
        cover = _alpha_cover(ctx, W, ib, (60, mast_top + 20, W - 60, mast_top + mast_h - 20), (left, top, dw))
        fg_ok = 0.02 <= cover <= 0.22
        if fg_ok:
            # The overall share can be small while one whole letter of ARTFOLIO disappears
            # behind the head; every letter cell must stay mostly visible.
            cell = (W - 120) / 8.0
            fg_ok = all(
                _alpha_cover(ctx, W, ib, (60 + i * cell, mast_top + 20, 60 + (i + 1) * cell, mast_top + mast_h - 20), (left, top, dw)) <= 0.35
                for i in range(8)
            )
    if not fg_ok and _is_portrait(ctx):
        # Without a safe cut-out the masthead would run across the face: drop the painting so
        # the head starts below the dateline and the masthead sits on the field above it.
        clear = mast_top + mast_h + 70
        top = max(top, min(clear - _story_box(ctx)[1] * dh, ib * 0.45))
        place = f"position:absolute;left:{left:.1f}px;top:{top:.1f}px;width:{dw:.1f}px;height:{dh:.1f}px;max-width:none;display:block;"
    scrim = f"linear-gradient(180deg, rgba({shade},0.58) 0px, rgba({shade},0.26) 220px, rgba({shade},0) 360px)"
    fg = ""
    if fg_ok:
        uri = ctx.assets.foreground_uri
        # The cut-out gets exactly the scrim the painting gets, so no light halo can form.
        fg = (
            f'<img class="fg" src="{uri}" alt="" style="{place}"/>'
            f'<div class="fgs" style="-webkit-mask-image:url(\'{uri}\');mask-image:url(\'{uri}\')"></div>'
        )
    tag_bg, tag_ink = _paint_accent(ctx)
    hl_w = W - 128
    hl_top, hl_h = ib + 40, 232
    size = _fill(ctx, hl_w, 2 if len(ctx.hl) <= 32 else 3, 124)
    css = base_css(ctx) + f"""
    .canvas {{ background:{field} !important; }}
    .box {{ position:absolute; left:0; top:0; width:{W}px; height:{ib}px; overflow:hidden; }}
    .bg {{ z-index:1; }}
    .scr {{ position:absolute; inset:0; background:{scrim}; z-index:2; }}
    .fade {{ position:absolute; left:0; right:0; bottom:0; height:130px; background:linear-gradient(0deg, rgba({fr},{fg_},{fb},1) 0%, rgba({fr},{fg_},{fb},0) 100%); z-index:45; }}
    .brand {{ left:24px; right:24px; top:{mast_top}px; height:{mast_h}px; text-align:center; font-size:142px; line-height:{mast_h}px; letter-spacing:0.07em; padding-left:0.07em; color:{_LIGHT if dark else _DARK}; z-index:30; overflow:hidden; }}
    .fg {{ z-index:40; }}
    .fgs {{ position:absolute; inset:0; background:{scrim}; z-index:41; -webkit-mask-size:{dw:.1f}px {dh:.1f}px; mask-size:{dw:.1f}px {dh:.1f}px; -webkit-mask-position:{left:.1f}px {top:.1f}px; mask-position:{left:.1f}px {top:.1f}px; -webkit-mask-repeat:no-repeat; mask-repeat:no-repeat; }}
    .dateline {{ position:absolute; left:64px; right:64px; top:{mast_top + mast_h + 14}px; display:flex; justify-content:space-between; color:{_LIGHT if dark else _DARK}; z-index:50; border-top:2px solid {_LIGHT if dark else _DARK}; padding-top:10px; font-size:19px; }}
    .tag {{ position:absolute; left:64px; top:{hl_top - 14}px; background:{tag_bg}; color:{tag_ink}; padding:7px 12px 6px; z-index:60; font-size:19px; transform:translateY(-100%); }}
    .hl-zone {{ position:absolute; left:64px; width:{hl_w}px; top:{hl_top}px; height:{hl_h}px; overflow:hidden; z-index:60; }}
    .hl {{ {_display_rule(ctx, size, lh=0.94, track='-0.015em', color=ink)} }}
    .cred {{ position:absolute; left:64px; right:64px; bottom:48px; display:flex; justify-content:space-between; gap:24px; color:{muted(ink, field)}; z-index:60; font-size:19px; }}
    """
    body = f"""
    <div class="box">
      <img class="bg" src="{ctx.assets.main_uri}" alt="" style="{place}"/>
      <div class="scr"></div>
      <div class="brand" data-role="brand">ARTFOLIO</div>
      {fg}
      <div class="fade"></div>
    </div>
    <div class="dateline mono" data-role="meta"><span>{esc(ctx.year or 'PLATE')}</span><span>{esc(ctx.museum)}</span></div>
    <div class="tag mono">COVER STORY</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="cred meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.art_title)[:60]}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Rebus (round 2): two recognisable details as pills, serif headline
# ---------------------------------------------------------------------------


def nm_inline_rebus(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    pill_ar = 2.3
    if _is_portrait(ctx):
        face = _story_box(ctx)
        # the eye band of the head box, then the next telling detail (hands, jewellery)
        fbox = (face[0], face[1] + (face[3] - face[1]) * 0.2, face[2], face[1] + (face[3] - face[1]) * 0.6)
        dets = [fbox] + _pick_details(ctx, 1, 0.2, exclude=(face,), sigma=0.32)
    else:
        dets = _pick_details(ctx, 2, 0.2, sigma=0.3)
    while len(dets) < 2:
        dets.append(detail_box(ctx.profile, len(dets)))
    regs = [_region_around(ctx, d, pill_ar, 1.2) for d in dets[:2]]
    groups = word_groups(ctx.hl, 4)
    slots = {0: 0}
    slots[len(groups) - 2 if len(groups) >= 3 else len(groups) - 1] = 1
    if len(groups) == 1:
        slots = {0: 0}
    parts = []
    for i, g in enumerate(groups):
        parts.append(f"<span>{esc(g)}</span>")
        if i in slots:
            parts.append(f' <span class="pill" style="background-image:url(\'{ctx.assets.main_uri}\');{_bg_style(regs[slots[i]])}"></span> ')
        else:
            parts.append(" ")
    rebus = "".join(parts).strip()
    m = 64
    side = ctx.ar < 0.62
    if side:
        aw, ah = fit_box(ctx.ar, 400, 1080)
        ax, ay = W - m - aw, (H - ah) // 2
        zl, zt = m, 150
        zw, zh = ax - 56 - m, 980
        base = 124
        fig_css = f"left:{ax}px; top:{ay + ah + 14}px; width:{aw}px;"
    else:
        aw, ah = fit_box(ctx.ar, W - 2 * m, 600 if ctx.ar < 1.0 else 560)
        ax, ay = (m if ctx.ar < 1.0 else W - m - aw), 128
        zl, zt = m, ay + ah + 52
        zw, zh = W - 2 * m, 1190 - (ay + ah + 52)
        base = 150
        if ctx.ar < 1.0:
            fig_css = f"left:{ax + aw + 28}px; top:{ay + ah - 52}px; width:{W - m - ax - aw - 28}px;"
        else:
            fig_css = f"left:{m}px; top:{ay}px; width:{max(120, ax - m - 24)}px;" if ax - m > 160 else f"left:{ax}px; top:{ay + ah + 12}px; width:{aw}px;"
    size = _fill(ctx, zw, 3 if not side else 5, base + 30, 60, text=ctx.hl + "xxxxxxxxxx")
    css = base_css(ctx) + f"""
    .brand {{ top:60px; left:{m}px; color:{p.ink}; }}
    .run {{ position:absolute; top:60px; right:{m}px; color:{p.muted_ink}; font-size:19px; }}
    .plate {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:5; }}
    .plate img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    .fig {{ position:absolute; {fig_css} color:{p.muted_ink}; z-index:6; font-size:19px; }}
    .hl-zone {{ position:absolute; left:{zl}px; width:{zw}px; top:{zt}px; height:{zh}px; overflow:hidden; z-index:10; display:flex; align-items:{'center' if side else 'flex-start'}; }}
    .hl {{ {_display_rule(ctx, size, lh=1.04, track='-0.015em')} text-wrap:pretty; }}
    .pill {{ display:inline-block; height:0.9em; width:{0.9 * pill_ar:.2f}em; border-radius:0.45em; vertical-align:-0.12em; margin:0 0.03em; box-shadow:inset 0 0 0 1px rgba(0,0,0,0.12); }}
    .cap {{ position:absolute; left:{m}px; right:{m}px; bottom:52px; display:flex; justify-content:space-between; gap:24px; color:{p.muted_ink}; border-top:2px solid {p.ink}; padding-top:12px; z-index:10; font-size:19px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="run mono" data-role="meta">{esc(ctx.year or ctx.kicker)}</div>
    <figure class="plate"><img src="{ctx.assets.main_uri}" alt=""/></figure>
    <div class="fig mono">FIG. 1<br/>THE WHOLE WORK</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(5, 60)}>{rebus}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Cut open (round 2): one straight cut through the calmest band of the work
# ---------------------------------------------------------------------------


def _calm_cut(ctx: EditorialContext) -> float:
    e = _energy(ctx)
    fy = ctx.profile.focal_xy[1]
    sb = _story_box(ctx)
    keep = [(sb[1] - 0.03, sb[3] + 0.03), (fy - 0.1, fy + 0.1)]
    best, best_cost = 0.5, 1e9
    for i in range(0, 77):
        y = 0.12 + i * 0.01
        band = (0.0, max(0.0, y - 0.04), 1.0, min(1.0, y + 0.04))
        cost = _box_mean(e, band) if e is not None else 1.0
        if any(a <= y <= b for a, b in keep):
            cost += 3.0
        cost += abs(y - 0.5) * 0.6
        if cost < best_cost:
            best, best_cost = y, cost
    return best


def nm_cut_open(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    m = 64
    cut = _calm_cut(ctx)
    n_lines = 1 if len(ctx.hl) <= 14 else (2 if len(ctx.hl) <= 32 else 3)
    gap = {1: 200, 2: 280, 3: 340}[n_lines]
    avail = 1350 - 116 - 116 - gap
    aw, ah = fit_box(ctx.ar, W - 2 * m, avail)
    ax = (W - aw) // 2
    ay = 116 + gap / 2 + (avail - ah) / 2  # the top half is lifted by half the gap
    top_h = cut * ah
    zh = gap - 68
    zt = ay + top_h - gap / 2 + 34  # the opening between the halves
    size = _fill(ctx, W - 2 * m, n_lines, 150)
    css = base_css(ctx) + f"""
    .brand {{ top:60px; left:{m}px; color:{p.ink}; }}
    .kick {{ position:absolute; top:60px; right:{m}px; color:{p.muted_ink}; font-size:19px; }}
    .half {{ position:absolute; left:{ax}px; width:{aw}px; overflow:hidden; z-index:5; box-shadow:0 12px 26px rgba(0,0,0,0.26); }}
    .half img {{ position:absolute; left:0; width:{aw}px; height:{ah}px; max-width:none; display:block; }}
    .t {{ top:{ay - gap / 2:.0f}px; height:{top_h:.0f}px; }}
    .t img {{ top:0; }}
    .b {{ top:{ay + top_h + gap / 2:.0f}px; height:{ah - top_h:.0f}px; }}
    .b img {{ top:{-top_h:.0f}px; }}
    .hl-zone {{ position:absolute; left:{m}px; right:{m}px; top:{zt:.0f}px; height:{zh}px; overflow:hidden; z-index:10; display:flex; align-items:center; justify-content:center; text-align:center; }}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.015em')} }}
    .cap {{ position:absolute; left:{m}px; right:{m}px; bottom:50px; display:flex; justify-content:space-between; gap:24px; color:{p.muted_ink}; z-index:10; font-size:19px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.year or ctx.kicker)}</div>
    <div class="half t"><img src="{ctx.assets.main_uri}" alt=""/></div>
    <div class="half b"><img src="{ctx.assets.main_uri}" alt=""/></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(n_lines + 1, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Zoom nest (round 2): nested windows on texture or hands, never across a face
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Open altarpiece (round 2): painted stone niches on the wings, no mirrored sitter
# ---------------------------------------------------------------------------


def nm_open_altarpiece(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    mono = ctx.assets.mono_uri or ctx.assets.main_uri
    theta = 32
    c = math.cos(math.radians(theta))
    wing_frac = 0.36
    pw, ph = fit_box(ctx.ar, 940 / (1 + 2 * wing_frac * c * 1.12), 700)
    pl = (W - pw) // 2
    pt = 170
    frame = "#2A211A" if luminance(p.ground) > 0.45 else "#A8864A"
    fb = 10
    sw = sorted_swatches(ctx)
    stone = mix(mix(sw[len(sw) // 2], "#9C978D", 0.65), "#FFFFFF", 0.12)
    stone_dk = mix(stone, "#000000", 0.35)
    hl_top = int(pt + ph * 1.08 + 70)
    hl_h = max(150, 1196 - hl_top)
    size = _fill(ctx, W - 128, 2 if hl_h < 260 else 3, 140)
    wing = pw * wing_frac
    niche = (
        f'<div class="niche"><span class="tex" style="background-image:url(\'{mono}\')"></span></div>'
    )
    css = base_css(ctx) + f"""
    .brand {{ top:60px; left:64px; color:{p.ink}; }}
    .kick {{ position:absolute; top:60px; right:64px; color:{p.muted_ink}; font-size:19px; }}
    .stage {{ position:absolute; left:0; top:0; width:{W}px; height:{H}px; perspective:1700px; perspective-origin:50% {pt + ph / 2:.0f}px; z-index:5; }}
    .panel {{ position:absolute; left:{pl}px; top:{pt}px; width:{pw}px; height:{ph}px; outline:{fb}px solid {frame}; box-shadow:0 26px 60px rgba(0,0,0,0.35); overflow:hidden; }}
    .panel img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    .wing {{ position:absolute; top:{pt}px; width:{wing:.1f}px; height:{ph}px; overflow:hidden; outline:{fb}px solid {frame}; background:linear-gradient(180deg, {mix(stone, '#FFFFFF', 0.10)}, {stone} 60%, {mix(stone, '#000000', 0.10)}); }}
    .niche {{ position:absolute; left:16%; right:16%; top:9%; bottom:9%; border-radius:999px 999px 6px 6px; background:radial-gradient(ellipse 70% 55% at 50% 30%, {mix(stone, '#FFFFFF', 0.18)} 0%, {stone_dk} 100%); box-shadow:inset 0 10px 22px rgba(0,0,0,0.35), 0 1px 0 rgba(255,255,255,0.35); overflow:hidden; }}
    .tex {{ position:absolute; inset:-20px; background-size:cover; background-position:50% 50%; filter:blur(16px) grayscale(1); opacity:0.28; mix-blend-mode:multiply; }}
    .wing::after {{ content:""; position:absolute; inset:0; }}
    .wl {{ left:{pl - wing - 2 * fb:.1f}px; transform-origin:100% 50%; transform:rotateY({theta}deg); }}
    .wl::after {{ background:linear-gradient(90deg, rgba(0,0,0,0.04), rgba(0,0,0,0.22)); }}
    .wr {{ left:{pl + pw + 2 * fb:.1f}px; transform-origin:0 50%; transform:rotateY(-{theta}deg); }}
    .wr::after {{ background:linear-gradient(270deg, rgba(0,0,0,0.04), rgba(0,0,0,0.22)); }}
    .hl-zone {{ position:absolute; left:64px; right:64px; top:{hl_top}px; height:{hl_h}px; overflow:hidden; z-index:10; text-align:center; display:flex; justify-content:center; align-items:flex-start; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.01em')} }}
    .cap {{ position:absolute; left:64px; right:64px; bottom:52px; display:flex; justify-content:space-between; gap:24px; color:{p.muted_ink}; z-index:10; font-size:19px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">WINGS IN GRISAILLE</div>
    <div class="stage">
      <div class="wing wl">{niche}</div>
      <figure class="panel"><img src="{ctx.assets.main_uri}" alt=""/></figure>
      <div class="wing wr">{niche}</div>
    </div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Leporello (round 2): folds snap clear of the subject, gentle shading
# ---------------------------------------------------------------------------


def _fold_stops(n: int, keep: tuple[float, float]) -> list[float]:
    """Fold positions (0..1) nearly even, moved off the ``keep`` span; returns panel edges."""
    folds = []
    for k in range(1, n):
        f = k / n
        if keep[0] < f < keep[1]:
            f = keep[0] if f - keep[0] < keep[1] - f else keep[1]
        folds.append(f)
    edges = [0.0]
    for f in sorted(folds):
        if f - edges[-1] >= 0.14 and 1 - f >= 0.14:
            edges.append(f)
    edges.append(1.0)
    return edges


def nm_leporello(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    vertical = ctx.ar < 0.6
    n = 4 if (ctx.ar >= 1.25 or ctx.ar < 0.5) else 3
    theta = 22
    c = math.cos(math.radians(theta))
    sb = _story_box(ctx)
    keep = ((sb[1] - 0.03, sb[3] + 0.03) if vertical else (sb[0] - 0.03, sb[2] + 0.03))
    edges = _fold_stops(n, keep)
    if vertical:
        aw, ah = fit_box(ctx.ar, 700, 900 / c)
        span_vis = ah * c
        left, top = (W - aw) / 2, 150
        length = ah
    else:
        aw, ah = fit_box(ctx.ar, 940 / c, 720)
        left, top = (W - aw * c) / 2, 160
        span_vis = ah
        length = aw
    inner = ""
    npan = len(edges) - 1
    for i in reversed(range(npan)):
        seg = (edges[i + 1] - edges[i]) * length
        prev = (edges[i] - edges[i - 1]) * length if i > 0 else 0.0
        ang = theta if i % 2 == 0 else -theta
        rot = (f"rotateX({ang if i == 0 else 2 * ang}deg)" if vertical else f"rotateY({-ang if i == 0 else -2 * ang}deg)")
        off = edges[i] * length
        if vertical:
            pos = f"left:0;top:{prev:.1f}px;width:{aw}px;height:{seg:.1f}px;transform-origin:50% 0;"
            img = f"left:0;top:{-off:.1f}px;width:{aw}px;height:{ah}px;"
            shade_dir = "180deg"
        else:
            pos = f"left:{prev:.1f}px;top:0;width:{seg:.1f}px;height:{ah}px;transform-origin:0 50%;"
            img = f"left:{-off:.1f}px;top:0;width:{aw}px;height:{ah}px;"
            shade_dir = "90deg"
        tone = "rgba(255,255,255,0.07), rgba(255,255,255,0.0)" if i % 2 == 0 else "rgba(0,0,0,0.15), rgba(0,0,0,0.05)"
        inner = (
            f'<div class="pn" style="{pos}transform:{rot};">'
            f'<div class="face"><img src="{ctx.assets.main_uri}" alt="" style="{img}"/>'
            f'<i class="sh" style="background:linear-gradient({shade_dir}, {tone})"></i></div>{inner}</div>'
        )
    if vertical:
        hl_left, hl_top = int(left + aw + 56), 300
        hl_w = int(W - 64 - hl_left)
        if hl_w < 300:
            left = 64
            hl_left = int(left + aw + 56)
            hl_w = W - 64 - hl_left
        hl_h = 640
        cap_css = f"left:{hl_left}px; width:{hl_w}px; top:{hl_top + hl_h + 30}px; flex-direction:column; gap:6px;"
        size = _fill(ctx, hl_w, 4, 120)
        lines = 5
    else:
        hl_left, hl_w = 64, W - 128
        hl_top = int(top + span_vis + 80)
        hl_h = max(150, 1190 - hl_top)
        cap_css = "left:64px; right:64px; bottom:54px; justify-content:space-between; gap:24px;"
        size = _fill(ctx, hl_w, 2 if hl_h < 250 else 3, 140)
        lines = 3
    css = base_css(ctx) + f"""
    .brand {{ top:60px; left:64px; color:{p.ink}; }}
    .kick {{ position:absolute; top:60px; right:64px; color:{p.muted_ink}; font-size:19px; }}
    .stage {{ position:absolute; left:0; top:0; width:{W}px; height:{H}px; z-index:5; }}
    .root {{ position:absolute; left:{left:.1f}px; top:{top:.1f}px; width:{aw}px; height:{ah}px; perspective:1500px; perspective-origin:50% 50%; transform-style:preserve-3d; }}
    .floor {{ position:absolute; left:{left + 20:.1f}px; top:{top + (span_vis if vertical else ah) - 30:.1f}px; width:{(aw if vertical else aw * c) - 40:.1f}px; height:40px; background:rgba(0,0,0,0.30); filter:blur(18px); z-index:4; }}
    .pn {{ position:absolute; transform-style:preserve-3d; }}
    .face {{ position:absolute; inset:0; overflow:hidden; }}
    .face img {{ position:absolute; max-width:none; display:block; }}
    .sh {{ position:absolute; inset:0; }}
    .hl-zone {{ position:absolute; left:{hl_left}px; width:{hl_w}px; top:{hl_top}px; height:{hl_h}px; overflow:hidden; z-index:10; display:flex; align-items:{'center' if vertical else 'flex-start'}; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.01em')} }}
    .cap {{ position:absolute; {cap_css} display:flex; color:{p.muted_ink}; z-index:10; border-top:2px solid {p.ink}; padding-top:12px; font-size:19px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">LEPORELLO, {npan} PANELS</div>
    <div class="floor"></div><div class="stage"><div class="root">{inner}</div></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(lines, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Belly band (round 2): the band finds the calmest band of the cover
# ---------------------------------------------------------------------------


def nm_belly_band(ctx: EditorialContext) -> tuple[str, str]:
    band_bg, band_ink = _dark_tone(ctx)
    long_hl = len(ctx.hl) > 30
    band_h = 340 if long_hl else 300
    sb = _story_box(ctx)
    pt = ((sb[0] + sb[2]) / 2, (sb[1] + sb[3]) / 2)
    left, top, dw, dh = _cover_geom(ctx.ar, W, H, pt, (0.5, 0.4))
    img_style = (
        f"position:absolute;left:{left:.1f}px;top:{top:.1f}px;width:{dw:.1f}px;height:{dh:.1f}px;max-width:none;display:block;"
    )
    e = _energy(ctx)
    fx, fy = ctx.profile.focal_xy
    if not _is_portrait(ctx):
        sb = _pick_details(ctx, 1, 0.24, sigma=0.3)[0]
    vx0, vx1 = -left / dw, (W - left) / dw
    best_t, best_cost = H - 150 - band_h, 1e9
    for t in range(130, H - 120 - band_h + 1, 10):
        y0n, y1n = (t - top) / dh, (t + band_h - top) / dh
        cost = _box_mean(e, (vx0, y0n, vx1, y1n)) if e is not None else 0.0
        if y0n - 0.02 < fy < y1n + 0.02:
            cost += 2.0
        ov = max(0.0, min(y1n, sb[3]) - max(y0n, sb[1])) / max(0.01, sb[3] - sb[1])
        cost += 2.5 * ov
        cost += 1.2 * math.exp(-(((y0n + y1n) / 2 - fy) / 0.3) ** 2)
        if cost < best_cost:
            best_t, best_cost = t, cost
    band_top = best_t
    size = _fill(ctx, W - 160, 3 if long_hl else 2, 136)
    css = base_css(ctx) + f"""
    .cover {{ position:absolute; inset:0; overflow:hidden; z-index:1; }}
    .hinge {{ position:absolute; left:46px; top:0; bottom:0; width:10px; background:linear-gradient(90deg, rgba(0,0,0,0.30), rgba(255,255,255,0.18) 45%, rgba(0,0,0,0.12)); z-index:3; }}
    .spine {{ position:absolute; left:0; top:0; bottom:0; width:46px; background:linear-gradient(90deg, rgba(0,0,0,0.38), rgba(0,0,0,0.12)); z-index:3; }}
    .tab {{ position:absolute; left:84px; top:{52 if band_top > 200 else H - 104}px; background:{band_bg}; padding:12px 18px 11px; z-index:10; }}
    .brand {{ position:static; color:{band_ink}; }}
    .band {{ position:absolute; left:0; right:0; top:{band_top}px; height:{band_h}px; background:{band_bg}; z-index:6; box-shadow:0 -6px 18px rgba(0,0,0,0.25), 0 10px 26px rgba(0,0,0,0.35); }}
    .band::before {{ content:""; position:absolute; left:0; right:0; top:0; height:3px; background:rgba(255,255,255,0.18); }}
    .band::after {{ content:""; position:absolute; right:0; top:0; bottom:0; width:60px; background:linear-gradient(90deg, rgba(0,0,0,0), rgba(0,0,0,0.22)); }}
    .bk {{ position:absolute; left:84px; top:24px; color:{muted(band_ink, band_bg)}; font-size:19px; }}
    .hl-zone {{ position:absolute; left:84px; right:76px; top:62px; height:{band_h - 62 - 76}px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=0.94, track='-0.01em', color=band_ink)} }}
    .cap {{ position:absolute; left:84px; right:76px; bottom:22px; display:flex; justify-content:space-between; gap:24px; color:{muted(band_ink, band_bg)}; font-size:19px; }}
    """
    body = f"""
    <div class="cover"><img src="{ctx.assets.main_uri}" alt="" style="{img_style}"/></div>
    <div class="spine"></div><div class="hinge"></div>
    <div class="tab"><span class="brand" data-role="brand">ARTFOLIO</span></div>
    <section class="band">
      <div class="bk mono" data-role="meta">{esc(ctx.year or ctx.kicker)}</div>
      <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
      <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    </section>
    """
    return css, body


# ---------------------------------------------------------------------------
# Lantern slide (round 2): slimmer bezel, flat ground, tall works fill the slide
# ---------------------------------------------------------------------------


def nm_lantern_slide(ctx: EditorialContext) -> tuple[str, str]:
    sx, sy, sw, sh = 56, 60, 968, 1226
    tape = 10
    mask = "#121110"
    label = "#F1EBDC"
    lab_ink = "#1A1714"
    inner_w = sw - 2 * tape
    inner_h = sh - 2 * tape
    mx0, my0 = sx + tape, sy + tape
    tall = ctx.ar < 0.6
    long_hl = len(ctx.hl) > 30
    if tall:
        # the scroll runs the full height of the slide; the labels stack in the side column
        aw, ah = fit_box(ctx.ar, inner_w * 0.5, inner_h - 48)
        ax, ay = mx0 + 26, my0 + (inner_h - ah) // 2
        lab_l = ax + aw + 30
        lab_w = mx0 + inner_w - 26 - lab_l
        lt_top = my0 + 24
        lb_top, lb_h = my0 + 24 + 64 + 20, inner_h - 48 - 64 - 20
        size = _fill(ctx, lab_w - 64, 5, 110)
        lines = 6
    else:
        top_lab_h = 64
        bot_lab_h = 320 if long_hl else 280
        open_w = inner_w - 52
        open_h = inner_h - top_lab_h - bot_lab_h - 60
        aw, ah = fit_box(ctx.ar, open_w, open_h)
        ax = sx + (sw - aw) // 2
        ay = my0 + 20 + top_lab_h + 10 + (open_h - ah) // 2
        lab_l, lab_w = mx0 + 26, inner_w - 52
        lt_top = my0 + 20
        lb_h = bot_lab_h
        lb_top = my0 + inner_h - 20 - bot_lab_h
        size = _fill(ctx, lab_w - 64, 3 if long_hl else 2, 128)
        lines = 3
    css = base_css(ctx) + f"""
    .glass {{ position:absolute; left:{sx}px; top:{sy}px; width:{sw}px; height:{sh}px; border-radius:5px; background:linear-gradient(135deg, #3A3936, #1C1B19 40%, #45433F 60%, #1A1917); box-shadow:0 24px 54px rgba(0,0,0,0.30), 0 2px 6px rgba(0,0,0,0.22); z-index:2; }}
    .mask {{ position:absolute; left:{mx0}px; top:{my0}px; width:{inner_w}px; height:{inner_h}px; background:{mask}; z-index:3; }}
    .art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:4; box-shadow:0 0 0 2px #000; }}
    .art img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    .lab {{ position:absolute; background:{label}; z-index:5; box-shadow:0 1px 2px rgba(0,0,0,0.4); box-sizing:border-box; }}
    .lt {{ left:{lab_l}px; top:{lt_top}px; width:{lab_w}px; height:56px; display:flex; align-items:center; justify-content:space-between; padding:0 24px; gap:16px; }}
    .brand {{ position:static; color:{lab_ink}; }}
    .lt .mono {{ color:#4A443C; font-size:18px; white-space:nowrap; }}
    .lb {{ left:{lab_l}px; top:{lb_top}px; width:{lab_w}px; height:{lb_h}px; padding:26px 30px 22px; display:flex; flex-direction:column; justify-content:{'flex-end' if tall else 'space-between'}; }}
    .hl-zone {{ flex:1; min-height:0; overflow:hidden; display:flex; align-items:{'flex-end' if tall else 'flex-start'}; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.01em', color=lab_ink)} }}
    .lb .meta {{ color:#4A443C; border-top:1.5px solid #2A2520; padding-top:10px; margin-top:12px; display:flex; {'flex-direction:column; gap:4px;' if tall else 'justify-content:space-between; gap:20px;'} font-size:19px; }}
    """
    body = f"""
    <div class="glass"></div><div class="mask"></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt=""/></figure>
    <div class="lab lt"><span class="brand" data-role="brand">ARTFOLIO</span><span class="mono" data-role="meta">{'SLIDE' if tall else 'LANTERN SLIDE'}{", " + esc(ctx.year) if ctx.year else ""}</span></div>
    <section class="lab lb">
      <div class="hl-zone"><h1 class="hl" {hl_attrs(lines, 58)}>{esc(ctx.hl)}</h1></div>
      <div class="meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    </section>
    """
    return css, body


# ---------------------------------------------------------------------------
# Two scales (round 2): near-level tape, the whole at full width when it fits
# ---------------------------------------------------------------------------


def nm_two_scales(ctx: EditorialContext) -> tuple[str, str]:
    if _is_portrait(ctx):
        sb = _story_box(ctx)
    else:
        sb = _pick_details(ctx, 1, 0.2, sigma=0.3)[0]
    pt = ((sb[0] + sb[2]) / 2, (sb[1] + sb[3]) / 2)
    ang = -3.5
    t = math.tan(math.radians(-ang))
    seam_mid = 720
    y_left, y_right = seam_mid + W / 2 * t, seam_mid - W / 2 * t
    field_h = seam_mid + 60
    deep, deep_ink = _dark_tone(ctx)
    full_h = W / ctx.ar
    if full_h <= field_h - 60:
        # the whole painting at full width, resting on the tape
        lw, dww, dhw = 0.0, float(W), full_h
        tw = seam_mid + 40 - full_h
    else:
        lw, tw, dww, dhw = _cover_geom(ctx.ar, W, field_h, pt, (0.5, 0.45))
    whole_style = f"position:absolute;left:{lw:.1f}px;top:{tw:.1f}px;width:{dww:.1f}px;height:{dhw:.1f}px;max-width:none;display:block;"
    zoom = 2.4 if ctx.profile.max_safe_zoom >= 2.2 else 1.7
    dw = dww * zoom
    dh = dw / ctx.ar
    if dh < H - min(y_left, y_right) + 40:
        dh = H - min(y_left, y_right) + 40
        dw = dh * ctx.ar
        zoom = dw / dww
    dl = min(0.0, max(W - dw, W * 0.5 - pt[0] * dw))
    dt = min(min(y_left, y_right) - 20, max(H - dh, (seam_mid + 330) - pt[1] * dh))
    band_h = 230 if len(ctx.hl) > 30 else 196
    size = _fill(ctx, 900, 2, 124)
    clip = f"polygon(0 {y_left:.0f}px, {W}px {y_right:.0f}px, {W}px {H}px, 0 {H}px)"
    css = base_css(ctx) + f"""
    .canvas {{ background:{deep} !important; }}
    .whole {{ position:absolute; left:0; top:0; width:{W}px; height:{field_h}px; overflow:hidden; z-index:1; background:{deep}; }}
    .det {{ position:absolute; inset:0; overflow:hidden; clip-path:{clip}; z-index:2; }}
    .det img {{ position:absolute; left:{dl:.1f}px; top:{dt:.1f}px; width:{dw:.1f}px; height:{dh:.1f}px; max-width:none; display:block; }}
    .band {{ position:absolute; left:-60px; width:{W + 120}px; top:{seam_mid - band_h / 2:.0f}px; height:{band_h}px; background:{_CREAM}; transform:rotate({ang}deg); z-index:5; box-shadow:0 12px 30px rgba(0,0,0,0.30); }}
    .hl-zone {{ position:absolute; left:{(W - 920) // 2 + 60}px; width:920px; top:20px; height:{band_h - 40}px; overflow:hidden; display:flex; align-items:center; justify-content:center; text-align:center; }}
    .hl {{ {_display_rule(ctx, size, lh=0.94, track='-0.005em', color=_CREAM_INK)} }}
    .tab {{ position:absolute; left:56px; top:52px; background:{_CREAM}; padding:12px 18px 11px; z-index:10; }}
    .brand {{ position:static; color:{_CREAM_INK}; }}
    .tg {{ position:absolute; right:56px; background:{_CREAM}; color:{_CREAM_INK}; padding:8px 14px 7px; z-index:10; font-family:"Inter", sans-serif; font-weight:600; font-size:20px; letter-spacing:0.12em; }}
    .cap {{ position:absolute; left:56px; right:56px; bottom:44px; display:flex; justify-content:space-between; gap:24px; z-index:10; }}
    .cap span {{ background:{_CREAM}; color:{_CREAM_INK}; padding:7px 12px 6px; font-size:19px; }}
    """
    body = f"""
    <div class="whole"><img src="{ctx.assets.main_uri}" alt="" style="{whole_style}"/></div>
    <div class="det"><img src="{ctx.assets.main_uri}" alt=""/></div>
    <div class="band"><div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div></div>
    <div class="tab"><span class="brand" data-role="brand">ARTFOLIO</span></div>
    <div class="tg" style="top:52px">WHOLE</div>
    <div class="tg" style="top:{int(y_right + band_h / 2 + 36)}px">DETAIL {zoom:.1f}X</div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "nm_detail_answer": nm_detail_answer,
    "nm_marginal_gloss": nm_marginal_gloss,
    "nm_masthead": nm_masthead,
    "nm_inline_rebus": nm_inline_rebus,
    "nm_cut_open": nm_cut_open,
    "nm_open_altarpiece": nm_open_altarpiece,
    "nm_leporello": nm_leporello,
    "nm_belly_band": nm_belly_band,
    "nm_lantern_slide": nm_lantern_slide,
    "nm_two_scales": nm_two_scales,
}
