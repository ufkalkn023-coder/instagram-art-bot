"""Phase 6.1 prototype studio C: experimental systems (see layouts_lab/__init__.py).

Every engine here derives a grid or a form from the artwork itself: its aspect ratio, focal
point, detail boxes and sampled pigments decide where the art and the type go.
"""

from __future__ import annotations

import math
import random
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from src.cover_lab.layouts_editorial import (
    EditorialContext,
    W,
    H,
    _display_rule,
    balanced_lines,
    base_css,
    best_ink,
    esc,
    fit_box,
    hl_attrs,
    luminance,
    mix,
    saturation,
    sorted_swatches,
)

_LIGHT, _DARK = "#FAF7F0", "#111214"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _base(ctx: EditorialContext) -> str:
    return base_css(ctx) + """
    .sy-w { position:absolute; overflow:hidden; }
    .sy-w img { position:absolute; display:block; max-width:none; }
    """


def _head_box(ctx: EditorialContext) -> tuple[float, float, float, float] | None:
    """On portraits, the top-ranked detail box when it sits above the focal point (the head)."""
    if not 0.55 < ctx.ar < 0.95:
        return None
    try:
        boxes = list(ctx.profile.roi_boxes_norm or [])
        if not boxes:
            return None
        x0, y0, x1, y1 = (float(v) for v in boxes[0])
        if (y0 + y1) / 2 < float(ctx.profile.focal_xy[1]) - 0.08:
            return x0, y0, x1, y1
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def _focus(ctx: EditorialContext) -> tuple[float, float]:
    """Crop anchor: the focal point; on portraits the head, so faces survive crops and cuts.

    The saliency focal point of a portrait usually lands on the chest or hands. The top-ranked
    detail box, when it sits above that point, is the head; otherwise fall back to the gaze band.
    """
    fx, fy = (float(v) for v in ctx.profile.focal_xy)
    if 0.55 < ctx.ar < 0.95:
        head = _head_box(ctx)
        if head:
            fx, fy = (head[0] + head[2]) / 2, (head[1] + head[3]) / 2
        else:
            try:
                fy = min(fy, float(ctx.profile.gaze_band_y))
            except (TypeError, ValueError, AttributeError):
                pass
    return min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))


def _cover(ar: float, bx: float, by: float, bw: float, bh: float, fx: float, fy: float,
           zoom: float = 1.0) -> tuple[float, float, float, float]:
    """Image rect (canvas coords) that covers the box with the focus as central as possible."""
    if bw / bh > ar:
        iw, ih = bw, bw / ar
    else:
        iw, ih = bh * ar, bh
    iw, ih = iw * zoom, ih * zoom
    ix = min(0.0, max(bw - iw, bw / 2 - fx * iw))
    iy = min(0.0, max(bh - ih, bh / 2 - fy * ih))
    return bx + ix, by + iy, iw, ih


def _win(uri: str, x: float, y: float, w: float, h: float, place: tuple[float, float, float, float],
         cls: str = "", style: str = "", attrs: str = "") -> str:
    ix, iy, iw, ih = place
    return (
        f'<div class="sy-w {cls}" {attrs} style="left:{x:.1f}px;top:{y:.1f}px;width:{w:.1f}px;height:{h:.1f}px;{style}">'
        f'<img src="{uri}" alt="" style="left:{ix - x:.1f}px;top:{iy - y:.1f}px;width:{iw:.1f}px;height:{ih:.1f}px"/></div>'
    )


def _rng(ctx: EditorialContext, salt: str = "") -> random.Random:
    return random.Random(f"{ctx.brief.artwork_id}|{salt}")


def _vivid(ctx: EditorialContext) -> str:
    sw = sorted_swatches(ctx)
    return max(sw, key=lambda s: saturation(s) * (0.35 + min(luminance(s), 0.65)))


def _sample(uri: str, box: tuple[float, float, float, float], cols: int, rows: int) -> list[list[str]] | None:
    """Mean colours of a ``cols`` x ``rows`` grid over the normalised ``box`` of the artwork.

    Reads the prepared main image so generated forms carry the painting's real pigments.
    Returns ``None`` when the file cannot be read (engines then fall back to the swatches).
    """
    try:
        from PIL import Image

        path = unquote(urlparse(uri).path)
        with Image.open(path) as im:
            im.draft("RGB", (640, 640))
            im = im.convert("RGB")
            w, h = im.size
            x0, y0, x1, y1 = box
            crop = im.crop((int(max(0, x0) * w), int(max(0, y0) * h),
                            max(int(max(0, x0) * w) + 1, int(min(1, x1) * w)),
                            max(int(max(0, y0) * h) + 1, int(min(1, y1) * h))))
            small = crop.resize((cols, rows), Image.Resampling.BOX)
            px = small.load()
            return [["#%02X%02X%02X" % px[c, r][:3] for c in range(cols)] for r in range(rows)]
    except Exception:  # noqa: BLE001 - sampling is decorative; never fail a render on it
        return None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


_CHAR_W = {
    "Barlow Condensed": 0.45, "Anton": 0.47, "Bebas Neue": 0.43, "Oswald": 0.5, "Unbounded": 0.9, "Syne": 0.78,
    "Archivo Black": 0.7, "Space Grotesk": 0.6, "Space Mono": 0.64, "IBM Plex Sans": 0.62, "Archivo": 0.6,
    "Familjen Grotesk": 0.56, "Hanken Grotesk": 0.56, "Schibsted Grotesk": 0.58, "Instrument Sans": 0.56,
    "Instrument Serif": 0.44, "Cormorant Garamond": 0.46, "Bodoni Moda": 0.52,
}


def _fit_size(ctx: EditorialContext, text: str, zw: float, zh: float, max_lines: int = 3, lh: float = 0.95,
              cap: int = 176, floor: int = 58) -> int:
    """Largest headline size that should fill a ``zw`` x ``zh`` zone (the DOM fitter trims the rest)."""
    cw = _CHAR_W.get(ctx.typo.display_family, 0.52)
    if ctx.typo.display_uppercase and ctx.typo.display_family not in _CHAR_W:
        cw *= 1.14
    best = float(floor)
    for n in range(1, max_lines + 1):
        lines = balanced_lines(text, n)
        longest = max(len(x) for x in lines)
        best = max(best, min(zh / (len(lines) * lh), zw / (max(longest, 4) * cw)))
    return int(max(floor, min(cap, best * 0.93)) * ctx.font_scale)


def _avg(colors: list[str]) -> str:
    n = max(1, len(colors))
    r = sum(int(c[1:3], 16) for c in colors) / n
    g = sum(int(c[3:5], 16) for c in colors) / n
    b = sum(int(c[5:7], 16) for c in colors) / n
    return "#%02X%02X%02X" % (int(r), int(g), int(b))


def _art_accent(ctx: EditorialContext, bg: str) -> str:
    """One accent per artwork: its most vivid pigment, pushed until it separates from ``bg``."""
    col = _vivid(ctx)
    toward = _DARK if luminance(bg) > 0.5 else _LIGHT
    for _ in range(6):
        if abs(luminance(col) - luminance(bg)) >= 0.32:
            break
        col = mix(col, toward, 0.2)
    return col


def _fit_cw(text: str, zw: float, zh: float, max_lines: int, lh: float, cap: int, cw: float, scale: float = 1.0) -> int:
    """``_fit_size`` for an engine that pins its own display face (``cw`` = mean glyph width in em)."""
    best = 58.0
    for n in range(1, max_lines + 1):
        lines = balanced_lines(text, n)
        best = max(best, min(zh / (len(lines) * lh), zw / (max(max(len(x) for x in lines), 4) * cw)))
    return int(max(58, min(cap, best * 0.93)) * scale)


def _foot_lg(ctx: EditorialContext, ink: str, sub: str, *, y: int = 1262, mx: int = 64) -> tuple[str, str]:
    """Footer with a credit line large enough for a phone: brand left, credit and museum right."""
    css = f"""
    .brand {{ left:{mx}px; top:{y + 6}px; color:{ink}; font-size:20px; }}
    .sy-foot {{ position:absolute; right:{mx}px; top:{y - 18}px; width:{W - 2 * mx - 250}px; text-align:right; color:{sub}; z-index:60; font-size:22px; line-height:1.25; }}
    """
    html = (
        '<div class="brand" data-role="brand">ARTFOLIO</div>'
        f'<div class="sy-foot"><div class="meta" data-role="meta" style="font-size:22px">{esc(ctx.credit)}</div>'
        f'<div class="meta" data-role="meta" style="font-size:22px">{esc(ctx.museum)}</div></div>'
    )
    return css, html


# ---------------------------------------------------------------------------
# 1. Golden-section spiral partition
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. Tilted modular grid
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. Edge strata: the painting's edge pigments extruded into a data skyline
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. Fan baselines: a radial grid with an off-canvas pivot
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Interval bands: the painting opened like an accordion, type in the intervals
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. Topographic blob: organic aperture with contour echoes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Tide line: the painting ends on a generated shoreline that fades into paper
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Moire halo: two ring systems interfere around the focal point
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. Zoom tunnel: three reading distances nested around the focal point
# ---------------------------------------------------------------------------


def sy_zoom_tunnel(ctx: EditorialContext) -> tuple[str, str]:
    """True colour at every level: a soft-focus close view, a sharper window, the whole work."""
    p = ctx.palette
    fx, fy = _focus(ctx)  # the head on portraits, the focal point elsewhere
    iw, ih = fit_box(ctx.ar, 640, 580)
    m = min(1.48, 968 / iw, 850 / ih)
    mw, mh = iw * m, ih * m
    cx, cy = 540.0, 62 + mh / 2
    panel_top = cy + mh / 2 + 62
    zoom_mid = 2.0
    zoom_out = min(4.2, max(2.8, float(ctx.profile.max_safe_zoom) * 1.3))
    mid_place = _cover(ctx.ar, cx - mw / 2, cy - mh / 2, mw, mh, fx, fy, zoom=zoom_mid / m)
    cov_w = max(W, panel_top * ctx.ar)
    out_place = _cover(ctx.ar, -30, -30, W + 60, panel_top + 60, fx, fy, zoom=max(1.0, zoom_out * iw / cov_w))
    real_out = out_place[2] / iw
    accent = _art_accent(ctx, p.ground)
    zt = panel_top + 34
    zh = 1232 - 14 - zt
    size = _fit_size(ctx, ctx.hl, W - 128, zh, 3, cap=160)
    fcss, fhtml = _foot_lg(ctx, p.ink, p.muted_ink)
    css = _base(ctx) + fcss + f"""
    .zt-out {{ z-index:1; }}
    .zt-out img {{ filter:blur(9px) brightness(0.86); }}
    .zt-mid {{ z-index:5; box-shadow:0 0 0 4px {p.ground}, 0 26px 60px rgba(0,0,0,0.42); }}
    .zt-in {{ z-index:8; box-shadow:0 0 0 8px {p.ground}, 0 22px 50px rgba(0,0,0,0.46); }}
    .zt-tag {{ position:absolute; z-index:12; background:{p.ground}; color:{p.ink}; font-family:"IBM Plex Mono", monospace; font-weight:500; font-size:24px; letter-spacing:0.04em; padding:6px 13px; }}
    .zt-panel {{ position:absolute; left:0; right:0; top:{panel_top:.0f}px; bottom:0; background:{p.ground}; z-index:14; border-top:10px solid {accent}; }}
    .hl-zone {{ position:absolute; left:64px; top:{zt:.0f}px; width:{W - 128}px; height:{zh:.0f}px; overflow:hidden; display:flex; align-items:center; z-index:20; }}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.015em')} width:100%; }}
    """
    body = f"""
    {_win(ctx.assets.main_uri, 0, 0, W, panel_top, out_place, cls="zt-out")}
    {_win(ctx.assets.main_uri, cx - mw / 2, cy - mh / 2, mw, mh, mid_place, cls="zt-mid")}
    {_win(ctx.assets.main_uri, cx - iw / 2, cy - ih / 2, iw, ih, (cx - iw / 2, cy - ih / 2, iw, ih), cls="zt-in")}
    <span class="zt-tag" style="left:22px;top:22px">x{real_out:.1f}</span>
    <span class="zt-tag" style="left:{cx - mw / 2 - 4:.0f}px;top:{cy - mh / 2 - 4:.0f}px">x{zoom_mid:.0f}</span>
    <span class="zt-tag" style="left:{cx - iw / 2 - 8:.0f}px;top:{cy - ih / 2 - 8:.0f}px">x1</span>
    <div class="zt-panel"></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    {fhtml}
    """
    return css, body


# ---------------------------------------------------------------------------
# 10. Aperture field: the whole plate, with its pigments scattering into a dot margin
# ---------------------------------------------------------------------------


def sy_aperture_field(ctx: EditorialContext) -> tuple[str, str]:
    """The painting is never perforated: the dots live only in the margin and carry its edge pigments."""
    p = ctx.palette
    uri = ctx.assets.main_uri
    pw, ph = fit_box(ctx.ar, 868, 770)
    px, py = (W - pw) / 2, 104.0
    zt = max(py + ph + 112, 1218 - 330)
    zh = 1218 - zt
    grid_n = 30
    grid = _sample(uri, (0, 0, 1, 1), grid_n, grid_n)
    sw = sorted_swatches(ctx)
    pitch, reach = 50.0, 250.0
    dots = []
    row = 0
    y = -pitch
    while y < zt - 16:
        x = -pitch + (pitch / 2 if row % 2 else 0)
        while x < W + pitch:
            dx = max(px - x, 0, x - (px + pw))
            dy = max(py - y, 0, y - (py + ph))
            d = math.hypot(dx, dy)
            if 0 < d < reach:
                r = 23.5 * (1 - d / reach) ** 0.85
                if y > py + ph:
                    r *= _clamp((zt - 26 - y) / 90, 0, 1)
                if r > 2.2:
                    u, v = (x - px) / pw, (y - py) / ph
                    u = -u if u < 0 else (2 - u if u > 1 else u)
                    v = -v if v < 0 else (2 - v if v > 1 else v)
                    u, v = _clamp(u, 0, 1), _clamp(v, 0, 1)
                    col = grid[int(v * (grid_n - 1))][int(u * (grid_n - 1))] if grid else sw[(row + int(x / pitch)) % len(sw)]
                    dots.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{col}"/>')
            x += pitch
        y += pitch * 0.866
        row += 1
    size = _fit_cw(ctx.hl, W - 128, zh, 3, 0.97, 132, 0.8, ctx.font_scale)
    fcss, fhtml = _foot_lg(ctx, p.ink, p.muted_ink)
    css = _base(ctx) + fcss + f"""
    .ap-svg {{ position:absolute; inset:0; z-index:2; }}
    .ap-art {{ z-index:6; }}
    .hl-zone {{ position:absolute; left:64px; top:{zt:.0f}px; width:{W - 128}px; height:{zh:.0f}px; overflow:hidden; display:flex; align-items:flex-end; z-index:20; }}
    .hl {{ font-family:"Syne", "Inter", sans-serif; font-weight:800; font-size:{size}px; line-height:0.97; letter-spacing:-0.035em; text-transform:uppercase; color:{p.ink}; text-wrap:balance; width:100%; }}
    """
    body = f"""
    <svg class="ap-svg" viewBox="0 0 {W} {H}">{''.join(dots)}</svg>
    {_win(uri, px, py, pw, ph, (px, py, pw, ph), cls="ap-art")}
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    {fhtml}
    """
    return css, body

# ---------------------------------------------------------------------------
# 11. Facet bloom: the plate crystallises outward into mirrored low-poly shards
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 12. Voronoi shards: the painting partitioned by its own points of interest
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. Iris rings: fine rings around the subject that carry on into the title field
# ---------------------------------------------------------------------------


def sy_iris_rings(ctx: EditorialContext) -> tuple[str, str]:
    """True colour everywhere. Hairline rings start outside the subject and thin by a fixed ratio."""
    p = ctx.palette
    uri = ctx.assets.main_uri
    bh = _clamp(W / ctx.ar, 640, 940)
    fx, fy = _focus(ctx)
    ix, iy, iw, ih = _cover(ctx.ar, 0, 0, W, bh, fx, fy)
    head = _head_box(ctx)
    if head:  # the first ring clears the whole head, so nothing crosses the face
        ox, oy = ix + (head[0] + head[2]) / 2 * iw, iy + (head[1] + head[3]) / 2 * ih
        r0 = 0.5 * math.hypot((head[2] - head[0]) * iw, (head[3] - head[1]) * ih) * 1.04
    else:
        tx, ty = (float(v) for v in ctx.profile.focal_xy)
        ox, oy = ix + tx * iw, iy + ty * ih
        r0 = 0.24 * min(W, bh) + 40
    ox, oy = _clamp(ox, 160, W - 160), _clamp(oy, 160, bh - 60)
    mean = _sample(uri, (0, 0, 1, 1), 1, 1)
    over = best_ink(mean[0][0] if mean else sorted_swatches(ctx)[len(sorted_swatches(ctx)) // 2])[0]
    accent = _art_accent(ctx, p.ground)
    radii, r, w = [], r0, 150.0
    while r < 1700:
        radii.append(r)
        r += w
        w = max(22.0, w * 0.82)
    on_art = "".join(
        f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="{rr:.1f}" fill="none" stroke="{over}" stroke-width="{max(1.4, 3.2 - 0.14 * i):.1f}" opacity="{max(0.4, 0.92 - 0.035 * i):.2f}"/>'
        for i, rr in enumerate(radii)
    )
    on_field = "".join(
        f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="{rr:.1f}" fill="none" stroke="{accent}" stroke-width="2" opacity="0.3"/>'
        for rr in radii if rr > bh - oy
    )
    zt = bh + 40
    zh = 1218 - zt
    size = _fit_size(ctx, ctx.hl, W - 128, zh, 3, cap=160)
    fcss, fhtml = _foot_lg(ctx, p.ink, p.muted_ink)
    css = _base(ctx) + fcss + f"""
    .ir-svg {{ position:absolute; left:0; top:0; z-index:4; }}
    .ir-low {{ position:absolute; left:0; top:{bh:.0f}px; z-index:3; }}
    .ir-base {{ position:absolute; left:0; right:0; top:{bh - 5:.0f}px; height:10px; background:{accent}; z-index:6; }}
    .hl-zone {{ position:absolute; left:64px; top:{zt:.0f}px; width:{W - 128}px; height:{zh:.0f}px; overflow:hidden; display:flex; align-items:flex-end; z-index:20; }}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.015em')} width:100%; }}
    """
    body = f"""
    {_win(uri, 0, 0, W, bh, (ix, iy, iw, ih))}
    <svg class="ir-svg" width="{W}" height="{bh:.0f}" viewBox="0 0 {W} {bh:.0f}">{on_art}</svg>
    <svg class="ir-low" width="{W}" height="{H - bh:.0f}" viewBox="0 {bh:.0f} {W} {H - bh:.0f}">{on_field}</svg>
    <div class="ir-base"></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    {fhtml}
    """
    return css, body


# ---------------------------------------------------------------------------
# 14. Aspect whirl: the painting's own rectangle rotates outward into the field
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 15. Ridgeline: the painting's light replotted as a terrain of lines
# ---------------------------------------------------------------------------


def sy_ridgeline(ctx: EditorialContext) -> tuple[str, str]:
    """The plate is the hero; a shallow plot directly under it (same width, column for column)
    redraws its light, each line in the pigment of the row it measures."""
    p = ctx.palette
    uri = ctx.assets.main_uri
    tall = ctx.ar < 0.62
    n_rows, n_s = 18, 60
    if tall:
        ph = 1060
        pw = int(ph * ctx.ar)
        px, py = 64.0, 84.0
        bx0 = px + pw + 52
        bx1 = W - 64.0
        top, bht, amp = py, 250.0, 40.0
        zl, zt = bx0, top + bht + 40
        zw, zh = bx1 - bx0, 1150 - zt
        lines, align = 6, "flex-start"
    else:
        pw, ph = fit_box(ctx.ar, 952, 640 if ctx.ar >= 1.1 else 700)
        px, py = (W - pw) / 2, 72.0
        bx0, bx1 = px, px + pw
        top, bht, amp = py + ph + 22, 188.0, 34.0
        zl, zt = 64.0, top + bht + 26
        zw, zh = W - 128.0, 1218 - (top + bht + 26)
        lines, align = 3, "flex-end"
    grid = _sample(uri, (0, 0, 1, 1), n_s, n_rows)
    if grid:
        lum = [[luminance(c) for c in row] for row in grid]
        tones = [_avg(row) for row in grid]
    else:
        rng = _rng(ctx, "ridge")
        lum = [[0.5 + 0.4 * math.sin(c / 6 + r / 3) * rng.random() for c in range(n_s)] for r in range(n_rows)]
        tones = [p.ink] * n_rows
    flat = [v for row in lum for v in row]
    lo, hi = min(flat), max(flat)
    span = (hi - lo) or 1.0
    paths = []
    for r in range(n_rows):
        base = top + amp + r * (bht - amp) / (n_rows - 1)
        vals = [((v - lo) / span) ** 1.1 for v in lum[r]]
        vals = [(vals[max(0, i - 1)] + 2 * vals[i] + vals[min(n_s - 1, i + 1)]) / 4 for i in range(n_s)]
        pts = [(bx0 + i * (bx1 - bx0) / (n_s - 1), base - amp * v) for i, v in enumerate(vals)]
        d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in pts)
        tone = tones[r]
        for _ in range(5):  # the row's own pigment, pushed until it reads on the ground
            if abs(luminance(tone) - luminance(p.ground)) >= 0.3:
                break
            tone = mix(tone, p.ink, 0.3)
        paths.append(
            f'<path d="{d} L {bx1:.1f} {base + 12:.1f} L {bx0:.1f} {base + 12:.1f} Z" fill="{p.ground}"/>'
            f'<path d="{d}" fill="none" stroke="{tone}" stroke-width="2.6" stroke-linejoin="round"/>'
        )
    size = _fit_cw(ctx.hl, zw, zh, lines, 0.95, 160, 0.6, ctx.font_scale)
    fcss, fhtml = _foot_lg(ctx, p.ink, p.muted_ink)
    css = _base(ctx) + fcss + f"""
    .rl-svg {{ position:absolute; inset:0; z-index:4; }}
    .rl-art {{ z-index:6; }}
    .hl-zone {{ position:absolute; left:{zl:.0f}px; top:{zt:.0f}px; width:{zw:.0f}px; height:{zh:.0f}px; overflow:hidden; display:flex; align-items:{align}; z-index:20; }}
    .hl {{ font-family:"Space Grotesk", "Inter", sans-serif; font-weight:700; font-size:{size}px; line-height:0.95; letter-spacing:-0.02em; color:{p.ink}; text-wrap:balance; width:100%; }}
    """
    body = f"""
    <svg class="rl-svg" viewBox="0 0 {W} {H}">{''.join(paths)}</svg>
    {_win(uri, px, py, pw, ph, (px, py, pw, ph), cls="rl-art")}
    <div class="hl-zone"><h1 class="hl" {hl_attrs(lines, 58)}>{esc(ctx.hl)}</h1></div>
    {fhtml}
    """
    return css, body


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "sy_zoom_tunnel": sy_zoom_tunnel,
    "sy_aperture_field": sy_aperture_field,
    "sy_iris_rings": sy_iris_rings,
    "sy_ridgeline": sy_ridgeline,
}
