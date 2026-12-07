"""Phase 6.1 prototype studio D: cinematic and poster cover engines.

Territory: title-sequence grammar, aspect-ratio frames as storytelling, light and shadow as
layout, poster traditions fused with historical paintings. Every engine derives its geometry
from the artwork aspect ratio and focal point, and never stretches the painting: crops are
computed explicitly by ``_crop`` (cover + zoom, anchored, clamped, resolution-capped).
"""

from __future__ import annotations

import math
from typing import Any, Callable

from src.cover_lab.design_system import apca_contrast_lc, hex_to_rgb
from src.cover_lab.layouts_editorial import (
    EditorialContext,
    H,
    W,
    _display_rule,
    base_css,
    esc,
    fit_box,
    hl_attrs,
    luminance,
    saturation,
    mix,
    sorted_swatches,
)

_PAPER = "#F4F0E8"
_BLACK = "#0E0E10"
BRAND = '<div class="brand" data-role="brand">ARTFOLIO</div>'


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"rgba({int(r)},{int(g)},{int(b)},{alpha:.3f})"


def _anchor(ctx: EditorialContext) -> tuple[float, float]:
    """Focal point; classic portrait formats lean towards the gaze band so heads survive crops."""
    fx, fy = (float(v) for v in ctx.profile.focal_xy)
    if 0.6 <= ctx.ar <= 0.95:
        gy = float(getattr(ctx.profile, "gaze_band_y", fy) or fy)
        fy = min(fy, gy + 0.04)
    return fx, fy


def _src_w(ctx: EditorialContext) -> float:
    w = float(getattr(ctx.profile, "width", 1600) or 1600)
    h = float(getattr(ctx.profile, "height", 1600) or 1600)
    return w * min(1.0, 1800.0 / max(w, h))


def _crop(ctx: EditorialContext, bw: float, bh: float, zoom: float = 1.0,
          at: tuple[float, float] | None = None, max_up: float = 1.7, bias_y: float = 0.0,
          ) -> tuple[str, tuple[float, float, float, float]]:
    """Inline style for an <img> inside a ``bw`` x ``bh`` overflow-hidden box.

    Cover fit times ``zoom``, centred on ``at`` (normalised), clamped to the image edges and
    capped so the source is never upscaled more than ``max_up``. Returns the style and the
    visible normalised box, so marks drawn elsewhere stay honest.
    """
    ar = ctx.ar
    if bw / bh > ar:
        iw, ih = bw, bw / ar
    else:
        iw, ih = bh * ar, bh
    zmax = max(1.0, _src_w(ctx) * max_up / iw)
    z = _clamp(zoom, 1.0, zmax)
    iw, ih = iw * z, ih * z
    fx, fy = at or _anchor(ctx)
    left = _clamp(bw / 2 - fx * iw, bw - iw, 0)
    top = _clamp(bh * (0.5 + bias_y) - fy * ih, bh - ih, 0)
    vis = (-left / iw, -top / ih, (bw - left) / iw, (bh - top) / ih)
    style = (f"position:absolute;left:{left:.1f}px;top:{top:.1f}px;width:{iw:.1f}px;"
             f"height:{ih:.1f}px;max-width:none;display:block;")
    return style, vis


def _img(ctx: EditorialContext, bw: float, bh: float, zoom: float = 1.0,
         at: tuple[float, float] | None = None, extra: str = "", uri: str | None = None) -> str:
    style, _ = _crop(ctx, bw, bh, zoom, at)
    return f'<img src="{uri or ctx.assets.main_uri}" alt="" style="{style}{extra}" />'


def _night(ctx: EditorialContext) -> tuple[str, str, str, str]:
    """Dark stage colours (bg, fg, muted, accent) whatever the palette's own mode is."""
    p = ctx.palette
    if luminance(p.ground) <= 0.2:
        bg, fg = p.ground, p.ink
    elif luminance(p.ink) <= 0.2:
        bg, fg = p.ink, p.ground
    else:
        bg, fg = _BLACK, _PAPER
    if luminance(fg) < 0.6:
        fg = _PAPER
    acc = p.accent if abs(apca_contrast_lc(p.accent, bg)) >= 45 else fg
    return bg, fg, mix(fg, bg, 0.34), acc


def _chip_css(bg: str, fg: str) -> str:
    return (f'.cn-chip {{ position:absolute; font-family:"IBM Plex Mono","Space Mono",monospace; '
            f"font-size:16px; line-height:1; letter-spacing:0.14em; text-transform:uppercase; "
            f"padding:7px 10px 6px; background:{bg}; color:{fg}; z-index:30; white-space:nowrap; }}")


_CW = {
    "Bebas Neue": 0.40, "Barlow Condensed": 0.42, "Anton": 0.46, "Oswald": 0.47,
    "Archivo Black": 0.68, "Syne": 0.68, "Unbounded": 0.80, "Space Grotesk": 0.56, "Space Mono": 0.62,
    "Instrument Serif": 0.42, "Cormorant Garamond": 0.44, "Bodoni Moda": 0.52, "Playfair Display": 0.52,
    "Fraunces": 0.54,
}


def _cw(ctx: EditorialContext) -> float:
    """Rough average glyph advance (em) of the display face, for sizing type to a zone."""
    base = _CW.get(ctx.typo.display_family, 0.52)
    if ctx.typo.display_uppercase and base < 0.6:
        base *= 1.12
    return base + float(ctx.typo.display_tracking_em or 0)


def _fit_size(ctx: EditorialContext, text: str, w: float, h: float, *, max_px: int, min_px: int = 58,
              lh: float = 1.0, fill: float = 0.74) -> int:
    """Largest display size whose wrapped text should fill ``fill`` of a ``w`` x ``h`` zone."""
    n = max(1, len(text.strip()))
    cw = _cw(ctx)
    by_area = math.sqrt(w * h * fill / (n * cw * lh))
    longest = max(len(x) for x in text.split()) if text.split() else n
    by_word = w / (longest * cw * 1.04)
    return int(_clamp(min(by_area, by_word, max_px) * ctx.font_scale, min_px, max_px))


def _stage(bg: str) -> str:
    return f'<div style="position:absolute;inset:0;background:{bg};z-index:0"></div>'


# ---------------------------------------------------------------------------
# 2. Light shaft: the painting in shadow, one diagonal beam through the focal point
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Subtitle still: a full-bleed frame under scope mattes, the headline as its subtitle
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Dolly tunnel: nested frames pull back from brushwork to the whole painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 10. Projector beam: the painting as the screen of a dark room, lit by one cone of light
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 11. Long shadow: the plate casts a hard poster shadow and the headline steps down its edge
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Round 2 (art-director review): painting-derived colour, salient details, truthful images
# ---------------------------------------------------------------------------


def _deep_tone(ctx: EditorialContext, lum: float = 0.075) -> str:
    """A deep ground taken from the painting's own pigments (never an unrelated poster colour)."""
    sw = sorted_swatches(ctx)
    tone = max(sw, key=lambda c: saturation(c) * (1.0 - abs(luminance(c) - 0.3)))
    for _ in range(40):
        if luminance(tone) <= lum:
            break
        tone = mix(tone, "#000000", 0.1)
    return tone


def _detail_points(ctx: EditorialContext, n: int, radius: float = 0.22) -> list[tuple[float, float]]:
    """Salient detail centres: the focal point, then ranked ROIs pulled inside ``radius`` of it.

    Pulling keeps details on the subject and off frame edges, mounts and blank grounds.
    """
    fx, fy = _anchor(ctx)
    pts = [(fx, fy)]

    def add(cx: float, cy: float) -> None:
        cx, cy = _clamp(cx, 0.14, 0.86), _clamp(cy, 0.14, 0.86)
        if all(math.hypot(cx - x, cy - y) >= 0.07 for x, y in pts):
            pts.append((cx, cy))

    raw = tuple(float(v) for v in ctx.profile.focal_xy)
    if math.hypot(raw[0] - fx, raw[1] - fy) > 0.085:
        pts.append(raw)
    for b in list(ctx.profile.roi_boxes_norm or []):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        d = math.hypot(cx - fx, cy - fy)
        if d > radius:
            cx, cy = fx + (cx - fx) * radius / d, fy + (cy - fy) * radius / d
        add(cx, cy)
    for ux, uy in ((1, 0), (-1, 0), (0, 1), (0, -1), (0.7, 0.7), (-0.7, -0.7), (0.7, -0.7), (-0.7, 0.7)):
        if len(pts) >= n:
            break
        add(fx + ux * radius * 0.8, fy + uy * radius * 0.8)
    return pts[:n]


def _foot(color: str, top: int = 1264) -> str:
    return (f".cn-foot {{ position:absolute; left:64px; right:64px; top:{top}px; display:flex; "
            f"justify-content:space-between; gap:40px; color:{color}; z-index:20; font-size:21px; line-height:1.3; }}")


def cn_push_in_sequence(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg, mu, acc = _night(ctx)
    rows = ctx.ar >= 1.15
    if rows:
        fh = 312
        fw = int(min(700, fh * ctx.ar))
        fh = int(fw / ctx.ar)
        xs = [64, 64 + (952 - fw) // 2, 1016 - fw]
        ys = [52, 52 + fh + 12, 52 + 2 * (fh + 12)]
        labels = [(xs[0] + fw + 24, ys[0] + fh - 62), (xs[1] + fw + 24, ys[1] + fh - 62), (64, ys[2] + fh - 62)]
        sep = "<br>"
    else:
        fw = 309
        fh = int(min(fw / ctx.ar, 760))
        fw = int(fh * ctx.ar)
        xs = [64, 64 + fw + 12, 64 + 2 * (fw + 12)]
        ys = [64, 124, 184]
        labels = [(xs[i], ys[i] + fh + 16) for i in range(3)]
        sep = "&nbsp;&nbsp;"
    end = ys[2] + fh + (0 if rows else 46)
    if 0.6 <= ctx.ar <= 0.95:                        # portrait formats: the close-up is the head
        gy = float(getattr(ctx.profile, "gaze_band_y", 0.35) or 0.35)
        close = (float(ctx.profile.focal_xy[0]), _clamp(gy - 0.07, 0.2, 0.3))
    else:
        close = _detail_points(ctx, 2, 0.12)[1]
    mid = ((0.5 + close[0]) / 2, (0.5 + close[1]) / 2)
    shots = [(1.0, (0.5, 0.5)), (1.7, mid), (2.9, close)]
    names = ["WIDE", "MEDIUM", "CLOSE"]
    frames = ""
    for i, (z, at) in enumerate(shots):
        frames += f'<div class="cn-fr" style="left:{xs[i]}px;top:{ys[i]}px">{_img(ctx, fw, fh, z, at)}</div>'
        lx, ly = labels[i]
        frames += f'<div class="cn-lab" style="left:{lx}px;top:{ly}px"><b>{i + 1:02d}</b>{sep}{names[i]}</div>'
    hl_top = end + 40
    size = _fit_size(ctx, ctx.hl, 952, 1236 - hl_top, max_px=200, lh=0.96)
    css = base_css(ctx) + _foot(mu) + f"""
    .cn-fr {{ position:absolute; width:{fw}px; height:{fh}px; overflow:hidden; z-index:10; background:{mix(bg, fg, 0.08)}; }}
    .cn-lab {{ position:absolute; z-index:20; font-family:"IBM Plex Mono","Space Mono",monospace; font-size:22px; letter-spacing:0.14em; line-height:1.3; color:{mix(fg, bg, 0.2)}; white-space:nowrap; }}
    .cn-lab b {{ color:{acc}; font-weight:500; }}
    .brand {{ top:{64 if rows else 24}px; right:64px; color:{fg}; }}
    .cn-hz {{ position:absolute; left:64px; top:{hl_top}px; width:952px; height:{1236 - hl_top}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.96, color=fg)} width:100%; }}
    """
    body = f"""
    {_stage(bg)}
    {frames}
    {BRAND}
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def cn_ratio_frames(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg, mu, acc = _night(ctx)
    tall = ctx.ar < 0.62
    if tall:
        aw, ah = fit_box(ctx.ar, 440, 1050)
        ax, ay = 64, 150
        hx, hy, hw, hh = ax + aw + 56, 150, W - 64 - (ax + aw + 56), 1050
    else:
        wide = ctx.ar >= 1.2
        aw, ah = fit_box(ctx.ar, W if wide else 952, 780)
        ax, ay = (W - aw) // 2, 140
        hx, hy, hw = 64, ay + ah + 48, 952
        hh = 1236 - hy
    fx, fy = (float(v) for v in ctx.profile.focal_xy)
    if 0.6 <= ctx.ar <= 0.95:
        # Portrait formats: centre the guides on the head so no frame edge crosses the eyes.
        gy = float(getattr(ctx.profile, "gaze_band_y", fy) or fy)
        fy = _clamp(gy - 0.05, 0.2, 0.3)
    frames = ""
    specs = [(1.333, "4:3", "tl"), (1.85, "1.85:1", "tr"), (2.39, "2.39:1", "bl")]
    for i, (r, label, corner) in enumerate(specs):
        w = min(aw, ah * r)
        h = w / r
        x = _clamp(fx * aw - w / 2, 0, aw - w)
        y = _clamp(fy * ah - h / 2, 0, ah - h)
        last = i == len(specs) - 1
        line = f"4px solid {acc}" if last else f"2px solid {_rgba(fg, 0.9)}"
        frames += (f'<div class="cn-rf" style="left:{x:.1f}px;top:{y:.1f}px;width:{w:.1f}px;height:{h:.1f}px;'
                   f'border:{line};"></div>')
        # labels hang outside their frame edge (above or below) so they never sit on the subject
        cx = x + 10 if corner in ("tl", "bl") else x + w - 10
        tx = "0" if corner in ("tl", "bl") else "-100%"
        if corner == "bl":
            cy, ty = min(y + h + 8, ah - 44), "0"
        else:
            cy, ty = max(y - 8, 44 + i * 0), "-100%"
            if y < 52:
                cy, ty = y + 10 + i * 46, "0"
        chip_bg, chip_fg = (acc, bg) if last else (_rgba(bg, 0.88), fg)
        frames += (f'<div class="cn-chip" style="left:{cx:.1f}px;top:{cy:.1f}px;transform:translate({tx},{ty});'
                   f'background:{chip_bg};color:{chip_fg}">{label}</div>')
    size = _fit_size(ctx, ctx.hl, hw, hh, max_px=190, lh=0.98, fill=0.7)
    css = base_css(ctx) + _chip_css(bg, fg) + _foot(mu, 1266) + f"""
    .cn-chip {{ font-size:24px; padding:8px 12px 7px; }}
    .brand {{ left:64px; top:62px; color:{fg}; }}
    .cn-kick {{ position:absolute; right:64px; top:58px; color:{mix(fg, bg, 0.2)}; z-index:20; font-size:21px; }}
    .cn-art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:10; }}
    .cn-art img {{ width:100%; height:100%; display:block; }}
    .cn-rf {{ position:absolute; box-shadow:0 0 0 3000px {_rgba(bg, 0.17)}; z-index:12; }}
    .cn-hz {{ position:absolute; left:{hx}px; top:{hy}px; width:{hw}px; height:{hh}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.98, color=fg)} width:100%; }}
    """
    body = f"""
    {_stage(bg)}
    {BRAND}
    <div class="cn-kick mono" data-role="meta">4:3 / 1.85:1 / 2.39:1</div>
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" />{frames}</div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(5 if tall else 4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def cn_reflection_pool(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg, mu, acc = _night(ctx)
    mirror = ctx.ar >= 1.15                      # a mirrored figure or roundel reads as a mistake
    bw, bh = fit_box(ctx.ar, W, 820)
    bleed = bw >= W - 2
    top = 0 if bleed else 84
    ax = (W - bw) // 2
    water = top + bh
    rh = min(420, H - water)
    hl_top = water + 60
    hl_h = 1236 - hl_top
    size = _fit_size(ctx, ctx.hl, 952, hl_h, max_px=230, lh=0.96, fill=0.7)
    fade = "linear-gradient(to bottom, rgba(0,0,0,0.20) 0%, rgba(0,0,0,0.07) 40%, transparent 78%)"
    if mirror:
        under = (f'<div class="cn-refl"><div><img src="{ctx.assets.main_uri}" alt="" /></div></div>'
                 f'<div class="cn-line"></div>')
    else:
        under = '<div class="cn-pool"></div>'
    css = base_css(ctx) + f"""
    .cn-art {{ position:absolute; left:{ax}px; top:{top}px; width:{bw}px; height:{bh}px; overflow:hidden; z-index:10; }}
    .cn-art img, .cn-refl img {{ width:100%; height:100%; display:block; }}
    .cn-refl {{ position:absolute; left:{ax}px; top:{water}px; width:{bw}px; height:{rh}px; overflow:hidden; z-index:8; -webkit-mask-image:{fade}; mask-image:{fade}; filter:blur(6px); }}
    .cn-refl > div {{ position:absolute; left:0; top:0; width:{bw}px; height:{bh}px; transform:scaleY(-1); }}
    .cn-line {{ position:absolute; left:0; right:0; top:{water}px; height:2px; background:{_rgba(fg, 0.5)}; z-index:12; }}
    .cn-pool {{ position:absolute; left:{ax - 80}px; top:{water - 6}px; width:{bw + 160}px; height:120px; z-index:8; background:radial-gradient(ellipse at 50% 0%, {_rgba(fg, 0.16)} 0%, {_rgba(fg, 0)} 68%); }}
    .cn-hz {{ position:absolute; left:64px; top:{hl_top}px; width:952px; height:{hl_h}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.96, color=fg)} width:100%; }}
    .brand {{ left:64px; top:1272px; color:{fg}; }}
    .cn-foot {{ position:absolute; right:64px; top:1264px; width:720px; text-align:right; color:{mix(fg, bg, 0.25)}; z-index:20; font-size:21px; }}
    """
    body = f"""
    {_stage(bg)}
    {under}
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" /></div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    {BRAND}
    <div class="cn-foot meta" data-role="meta">{esc(ctx.credit)} &middot; {esc(ctx.museum)}</div>
    """
    return css, body


def cn_pan_storyboard(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    bg, fg, mu = p.ground, p.ink, p.muted_ink
    horizontal = ctx.ar >= 1.15
    frames = ""
    if horizontal:
        n, gap = 4, 12
        aw, ah = fit_box(ctx.ar, 952, 600)
        ax, ay = 64, 132
        tw = (952 - (n - 1) * gap) // n
        th = int(tw * 0.75)
        sy = ay + ah + 28
        pts = sorted(_detail_points(ctx, n, 0.15), key=lambda q: q[0])
        for i, at in enumerate(pts):
            x = 64 + i * (tw + gap)
            frames += (f'<div class="cn-tile" style="left:{x}px;top:{sy}px">{_img(ctx, tw, th, 3.4, at)}</div>'
                       f'<div class="cn-num" style="left:{x}px;top:{sy + th + 10}px">{i + 1:02d}</div>')
        hx, hy, hw = 64, sy + th + 64, 952
    else:
        n, gap = 5, 12
        tw = 170
        sx = 1016 - tw
        th = (1104 - (n - 1) * gap) // n
        z = 3.6 if ctx.ar > 0.55 else 1.6
        pts = sorted(_detail_points(ctx, n, 0.15), key=lambda q: q[1])
        for i, at in enumerate(pts):
            y = 132 + i * (th + gap)
            frames += (f'<div class="cn-tile" style="left:{sx}px;top:{y}px">{_img(ctx, tw, th, z, at)}</div>'
                       f'<div class="cn-num" style="left:{sx - 40}px;top:{y + 2}px">{i + 1:02d}</div>')
        aw, ah = fit_box(ctx.ar, 690, 780)
        ax, ay = 64, 132
        hx, hy, hw = 64, ay + ah + 44, 700
    hh = 1236 - hy
    size = _fit_size(ctx, ctx.hl, hw, hh, max_px=180, lh=0.98, fill=0.7)
    css = base_css(ctx) + f"""
    .brand {{ left:64px; top:60px; color:{fg}; }}
    .cn-kick {{ position:absolute; right:64px; top:56px; color:{mu}; z-index:20; font-size:21px; }}
    .cn-art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:10; }}
    .cn-art img {{ width:100%; height:100%; display:block; }}
    .cn-tile {{ position:absolute; width:{tw}px; height:{th}px; overflow:hidden; z-index:8; background:{mix(bg, fg, 0.1)}; }}
    .cn-num {{ position:absolute; z-index:9; font-family:"IBM Plex Mono","Space Mono",monospace; font-size:22px; letter-spacing:0.1em; color:{mu}; }}
    .cn-hz {{ position:absolute; left:{hx}px; top:{hy}px; width:{hw}px; height:{hh}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.98, color=fg)} width:100%; }}
    .cn-foot {{ position:absolute; left:64px; width:{hw}px; top:1264px; display:flex; justify-content:space-between; gap:32px; color:{mu}; z-index:20; font-size:21px; line-height:1.3; }}
    """
    body = f"""
    {BRAND}
    <div class="cn-kick mono" data-role="meta">{n} details</div>
    {frames}
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" /></div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def cn_ghost_backdrop(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg = "#0B0B0C", _PAPER                      # neutral: the echo is darkened, never recoloured
    back = _img(ctx, W + 40, H + 40, 2.2, extra="filter:blur(5px) brightness(0.42);")
    pw, ph = fit_box(ctx.ar, 760, 760 if ctx.ar > 0.55 else 900)
    px, py = W - 64 - pw, 1196 - ph
    hy = 146
    if py - 44 - hy >= 230:
        hx, hw, hh = 64, 952, py - 44 - hy
    else:                                            # very tall plate: the title takes the left column
        hx, hw, hh = 64, px - 64 - 48, 1050
    size = _fit_size(ctx, ctx.hl, hw, hh, max_px=220, lh=0.95, fill=0.72)
    css = base_css(ctx) + _foot(mix(fg, bg, 0.18), 1258) + f"""
    .cn-back {{ position:absolute; left:-20px; top:-20px; width:{W + 40}px; height:{H + 40}px; overflow:hidden; z-index:2; }}
    .cn-veil {{ position:absolute; inset:0; z-index:4; background:linear-gradient(to bottom, rgba(0,0,0,0.42) 0%, rgba(0,0,0,0.16) 55%, rgba(0,0,0,0.46) 100%); }}
    .brand {{ left:64px; top:62px; color:{fg}; }}
    .cn-kick {{ position:absolute; right:64px; top:58px; color:{mix(fg, bg, 0.18)}; z-index:20; font-size:21px; }}
    .cn-hz {{ position:absolute; left:{hx}px; top:{hy}px; width:{hw}px; height:{hh}px; overflow:hidden; z-index:20; display:flex; align-items:flex-start; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.95, color=fg)} width:100%; }}
    .cn-plate {{ position:absolute; left:{px}px; top:{py}px; width:{pw}px; height:{ph}px; z-index:12; box-shadow:0 0 0 2px {_rgba(fg, 0.92)}, 0 30px 80px 10px rgba(0,0,0,0.6); }}
    .cn-plate img {{ width:100%; height:100%; display:block; }}
    """
    body = f"""
    {_stage(bg)}
    <div class="cn-back">{back}</div>
    <div class="cn-veil"></div>
    {BRAND}
    <div class="cn-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(5, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-plate"><img src="{ctx.assets.main_uri}" alt="" /></div>
    <div class="cn-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def cn_fade_billing(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg = "#0B0B0C", _PAPER                      # neutral black ground on every artwork
    mu = mix(fg, bg, 0.36)
    sw = sorted_swatches(ctx)
    acc = mix(sw[-1], fg, 0.3)
    bh = int(_clamp(W / ctx.ar, 620, 1080))
    style, _ = _crop(ctx, W, bh, bias_y=-0.06)
    fade = "linear-gradient(to bottom, #000 0%, #000 70%, rgba(0,0,0,0.72) 84%, transparent 100%)"
    hy = int(bh * 0.875)
    hb = 1122
    hh = hb - hy
    size = _fit_size(ctx, ctx.hl, 952, hh, max_px=220, lh=0.95, fill=0.74)
    artist = str(ctx.brief.artist or "").strip()
    if len(artist) > 30 and "(" in artist:
        artist = artist.split("(")[0].strip()
    l1 = f"<small>A work by</small> {esc(artist)}" if artist else esc(ctx.credit)
    l2 = f"<small>Collection</small> {esc(ctx.museum)}"
    css = base_css(ctx) + f"""
    .cn-art {{ position:absolute; left:0; top:0; width:{W}px; height:{bh}px; overflow:hidden; z-index:5; -webkit-mask-image:{fade}; mask-image:{fade}; }}
    .cn-scrim {{ position:absolute; left:0; right:0; top:{hy - 40}px; height:{hh + 80}px; z-index:8; background:linear-gradient(to bottom, {_rgba(bg, 0)} 0%, {_rgba(bg, 0.6)} 45%, {_rgba(bg, 0)} 100%); }}
    .cn-hz {{ position:absolute; left:64px; top:{hy}px; width:952px; height:{hh}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; justify-content:center; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.95, color=fg)} width:100%; text-align:center; text-shadow:0 2px 26px {_rgba(bg, 0.85)}; }}
    .cn-bill {{ position:absolute; left:64px; width:952px; bottom:84px; z-index:20; font-family:"Barlow Condensed","Oswald",sans-serif; font-weight:600; font-size:54px; line-height:1.08; letter-spacing:0.03em; word-spacing:0.1em; text-transform:uppercase; color:{mix(fg, bg, 0.06)}; text-align:center; }}
    .cn-bill small {{ font-size:29px; letter-spacing:0.12em; color:{mu}; position:relative; top:-12px; margin-right:0.25em; }}
    .brand {{ left:64px; right:64px; top:1290px; text-align:center; color:{acc}; }}
    """
    body = f"""
    {_stage(bg)}
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" style="{style}" /></div>
    <div class="cn-scrim"></div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-bill" data-role="meta"><div>{l1}</div><div>{l2}</div></div>
    {BRAND}
    """
    return css, body


def cn_overprint_disc(ctx: EditorialContext) -> tuple[str, str]:
    sw = sorted_swatches(ctx)
    bg = mix(sw[-1], _PAPER, 0.72) if luminance(sw[-1]) > 0.5 else _PAPER
    fg, mu = _BLACK, mix(_BLACK, bg, 0.34)
    disc = _deep_tone(ctx, 0.15)                     # the painting's own deep pigment, not a poster ink
    ink = _PAPER
    aw, ah = fit_box(ctx.ar, 952, 700)
    ax, ay = W - 64 - aw, 132
    y1 = ay + ah
    r = int(_clamp((H + 24 - y1) / 1.86, 250, 360))
    # The disc only bites the lower corner farthest from the focal point and the detail boxes.
    pts = [tuple(float(v) for v in ctx.profile.focal_xy)] + [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                                                             for b in list(ctx.profile.roi_boxes_norm or [])[:2]]
    left_weight = sum(1 for x, y in pts if x < 0.5 and y > 0.5)
    right_weight = sum(1 for x, y in pts if x >= 0.5 and y > 0.5)
    left_side = left_weight <= right_weight
    if aw < 700:
        left_side = True                             # narrow plates hang right, the disc takes the open left
    cx = 44 + r if left_side else W - 44 - r
    cy = min(y1 + int(r * (0.86 if ctx.ar < 1.3 else 0.97)), H + 24 - r)
    side = int(r * 1.38)
    zx, zy = cx - side // 2, cy - side // 2
    size = _fit_size(ctx, ctx.hl, side, side, max_px=170, lh=0.96, fill=0.56)
    if left_side:
        meta_pos = f"left:{cx + r + 36}px; right:64px; text-align:right;"
    else:
        meta_pos = f"left:64px; width:{cx - r - 36 - 64}px;"
        ax = 64 if aw < 952 else ax
    css = base_css(ctx) + f"""
    .brand {{ left:64px; top:62px; color:{fg}; }}
    .cn-kick {{ position:absolute; right:64px; top:56px; width:680px; text-align:right; color:{mu}; z-index:20; font-size:21px; }}
    .cn-art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; z-index:5; }}
    .cn-art img {{ width:100%; height:100%; display:block; }}
    .cn-disc {{ position:absolute; left:{cx - r}px; top:{cy - r}px; width:{2 * r}px; height:{2 * r}px; border-radius:50%; background:{disc}; mix-blend-mode:multiply; z-index:10; }}
    .cn-hz {{ position:absolute; left:{zx}px; top:{zy}px; width:{side}px; height:{side}px; overflow:hidden; z-index:20; display:flex; align-items:center; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.96, color=ink)} width:100%; }}
    .cn-meta {{ position:absolute; {meta_pos} bottom:64px; color:{mu}; z-index:20; font-size:21px; line-height:1.4; }}
    """
    body = f"""
    {_stage(bg)}
    {BRAND}
    <div class="cn-kick meta" data-role="meta">{esc(ctx.credit)}</div>
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" /></div>
    <div class="cn-disc"></div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-meta meta" data-role="meta">{esc(ctx.museum)}</div>
    """
    return css, body


def cn_step_print(ctx: EditorialContext) -> tuple[str, str]:
    bg, fg, mu, acc = _night(ctx)
    n = 4 if ctx.ar < 0.6 else 6
    step = 44
    aw, ah = fit_box(ctx.ar, 952 - n * step, 720)
    ax, ay = 64, 132
    fx = float(_anchor(ctx)[0])
    # Each exposure repeats one column of the painted surface beside the subject (never the
    # outer mount), so the trail carries texture on roundels and mounted scrolls too.
    xe = fx + 0.37 if fx <= 0.6 else fx - 0.37
    x0 = _clamp(_clamp(xe, 0.1, 0.9) * aw - step / 2, 0, aw - step)
    echoes = ""
    for i in range(1, n + 1):
        op = 0.7 * (1 - i / (n + 1)) ** 1.4 + 0.06
        sx = x0
        echoes += (f'<div class="cn-echo" style="left:{ax + aw + (i - 1) * step}px;opacity:{op:.2f}">'
                   f'<img src="{ctx.assets.main_uri}" alt="" style="position:absolute;left:{-sx:.1f}px;top:0;'
                   f'width:{aw}px;height:{ah}px;max-width:none" /></div>')
    hy = ay + ah + 52
    hh = 1236 - hy
    size = _fit_size(ctx, ctx.hl, 952, hh, max_px=210, lh=0.96, fill=0.72)
    css = base_css(ctx) + _foot(mix(fg, bg, 0.25), 1266) + f"""
    .brand {{ left:64px; top:62px; color:{fg}; }}
    .cn-kick {{ position:absolute; right:64px; top:58px; color:{mix(fg, bg, 0.25)}; z-index:20; font-size:21px; }}
    .cn-echo {{ position:absolute; top:{ay}px; width:{step - 3}px; height:{ah}px; z-index:6; overflow:hidden; }}
    .cn-art img {{ width:100%; height:100%; display:block; }}
    .cn-art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; z-index:10; }}
    .cn-hz {{ position:absolute; left:64px; top:{hy}px; width:952px; height:{hh}px; overflow:hidden; z-index:20; display:flex; align-items:flex-end; }}
    .cn-hl {{ {_display_rule(ctx, size, lh=0.96, color=fg)} width:100%; }}
    """
    body = f"""
    {_stage(bg)}
    {BRAND}
    <div class="cn-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    {echoes}
    <div class="cn-art"><img src="{ctx.assets.main_uri}" alt="" /></div>
    <div class="cn-hz"><h1 class="cn-hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cn-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "cn_push_in_sequence": cn_push_in_sequence,
    "cn_ratio_frames": cn_ratio_frames,
    "cn_reflection_pool": cn_reflection_pool,
    "cn_pan_storyboard": cn_pan_storyboard,
    "cn_ghost_backdrop": cn_ghost_backdrop,
    "cn_fade_billing": cn_fade_billing,
    "cn_overprint_disc": cn_overprint_disc,
    "cn_step_print": cn_step_print,
}
