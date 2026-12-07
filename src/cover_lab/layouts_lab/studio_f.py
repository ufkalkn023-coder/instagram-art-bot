"""Phase 6.1 prototype studio F: SHAPE AND MATERIAL.

Geometric and organic forms as frames and masks (lenses, leaves, blobs, hexagons, torn paper,
scallops, folded sheets, glass) where size and position follow the artwork's aspect and focal
point. Engine ids and composition ids share the ``sh_`` prefix.
"""

from __future__ import annotations

import random
import zlib
from typing import Any, Callable

from src.cover_lab.layouts_editorial import base_css as _base_css
from src.cover_lab.layouts_editorial import (
    EditorialContext, esc, fit_box, area_box, hl_size, hl_attrs, mix, luminance, saturation, best_ink, muted, sorted_swatches,
    _display_rule, W,
)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_PAPER = "#F4EFE3"


def base_css(ctx: EditorialContext) -> str:
    return _base_css(ctx) + """
    .canvas img { display:block; max-width:none; width:100%; height:100%; object-fit:cover; }
    """


def _rng(ctx: EditorialContext, salt: str = "") -> random.Random:
    return random.Random(zlib.crc32((ctx.hl + salt).encode("utf-8")))


def _art_accent(ctx: EditorialContext) -> str:
    """One accent sampled from the painting's own swatches (most saturated mid-tone), not from the palette."""
    cands = [c for c in sorted_swatches(ctx) if 0.16 < luminance(c) < 0.72]
    if not cands:
        return ctx.palette.accent
    return max(cands, key=lambda c: saturation(c) * (1 - abs(luminance(c) - 0.4)))


def _noise_css(opacity: float = 0.16, freq: float = 0.9, size: int = 240) -> str:
    svg = (
        f"<svg xmlns='http://www.w3.org/2000/svg' width='{size}' height='{size}'>"
        f"<filter id='n'><feTurbulence type='fractalNoise' baseFrequency='{freq}' numOctaves='2' stitchTiles='stitch'/>"
        f"<feColorMatrix values='0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 {opacity * 3:.2f} 0'/></filter>"
        f"<rect width='100%' height='100%' filter='url(%23n)'/></svg>"
    )
    return f'url("data:image/svg+xml;utf8,{svg}")'


def _torn_polygon(w: float, h: float, rng: random.Random, amp: float = 7.0, step: float = 15.0,
                  edges: str = "tblr", inset: float = 0.0) -> str:
    """Deckled / torn clip-path polygon in px for a ``w`` x ``h`` box (fibrous jitter, two scales)."""
    def jit(base_amp: float) -> float:
        return (rng.random() - 0.5) * 2 * base_amp

    def edge(n: int, flat: bool) -> list[float]:
        out, drift = [], 0.0
        for _ in range(n):
            drift = drift * 0.7 + jit(amp * 0.55)
            out.append(inset + (0.0 if flat else abs(drift) + abs(jit(amp * 0.45))))
        return out

    nx, ny = max(4, int(w / step)), max(4, int(h / step))
    pts: list[tuple[float, float]] = []
    top = edge(nx + 1, "t" not in edges)
    for i in range(nx + 1):
        pts.append((w * i / nx, top[i]))
    right = edge(ny + 1, "r" not in edges)
    for j in range(1, ny + 1):
        pts.append((w - right[j], h * j / ny))
    bottom = edge(nx + 1, "b" not in edges)
    for i in range(nx - 1, -1, -1):
        pts.append((w * i / nx, h - bottom[i]))
    left = edge(ny + 1, "l" not in edges)
    for j in range(ny - 1, 0, -1):
        pts.append((left[j], h * j / ny))
    return "polygon(" + ",".join(f"{x:.1f}px {y:.1f}px" for x, y in pts) + ")"


def _shadow(strength: float = 1.0, lift: int = 1) -> str:
    """Layered drop shadow for cut paper (contact + soft ambient)."""
    a = strength
    return (
        f"drop-shadow(0 {1 * lift}px {1 * lift}px rgba(20,14,8,{0.35 * a:.2f})) "
        f"drop-shadow(0 {6 * lift}px {8 * lift}px rgba(20,14,8,{0.22 * a:.2f})) "
        f"drop-shadow(0 {16 * lift}px {22 * lift}px rgba(20,14,8,{0.16 * a:.2f}))"
    )


def _meta_row(ctx: EditorialContext, color: str, left: int = 64, bottom: int = 56) -> tuple[str, str]:
    css = (f".sh-foot {{ position:absolute; left:{left}px; right:{left}px; bottom:{bottom}px; display:flex; "
           f"justify-content:space-between; gap:24px; color:{color}; z-index:40; }}")
    html = f'<div class="sh-foot meta"><span data-role="meta">{esc(ctx.credit)}</span><span data-role="meta">{esc(ctx.museum)}</span></div>'
    return css, html


def _lines_for(ctx: EditorialContext, short: int = 2, long: int = 3) -> int:
    return short if len(ctx.hl) <= 26 else long


# ---------------------------------------------------------------------------
# 1. Deckled sheet: the painting printed on torn paper over a coloured ground
# ---------------------------------------------------------------------------


def sh_deckled_sheet(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    rng = _rng(ctx, "deckle")
    tall = ctx.ar < 0.62
    if tall:
        pw, ph = fit_box(ctx.ar, 400, 900)
        px, py = 70, 170
    elif ctx.ar >= 1.15:
        pw, ph = fit_box(ctx.ar, W - 130, 700)
        px, py = (W - pw) // 2, 1195 - ph - 15
    else:
        pw, ph = area_box(ctx.ar, 700_000, W - 150, 820)
        px, py = (W - pw) // 2, 170
    rim = 15
    rim_poly = _torn_polygon(pw + 2 * rim, ph + 2 * rim, rng, amp=8, step=13)
    img_poly = _torn_polygon(pw, ph, rng, amp=5, step=11)
    ink = best_ink(p.ground)[0]
    paper = mix(_PAPER, p.ground, 0.06)
    if tall:
        zl, zt, zw = px + pw + 70, 170, W - (px + pw + 70) - 60
        zh = 900
        size = hl_size(ctx.hl, 128, 56, ctx.font_scale, ref_chars=12)
        hl_css = f".hl-zone {{ position:absolute; left:{zl}px; top:{zt}px; width:{zw}px; height:{zh}px; overflow:hidden; z-index:30; }}"
        hl_lines = 6
    elif ctx.ar >= 1.15:
        size = hl_size(ctx.hl, 150, 58, ctx.font_scale, ref_chars=12)
        hl_css = (f".hl-zone {{ position:absolute; left:70px; right:70px; top:130px; height:{py - 15 - 130 - 40}px; overflow:hidden; "
                  f"z-index:30; display:flex; align-items:flex-end; }}")
        hl_lines = _lines_for(ctx, 3, 4)
    else:
        zt = py + ph + 60
        size = hl_size(ctx.hl, 120, 56, ctx.font_scale, ref_chars=14)
        hl_css = f".hl-zone {{ position:absolute; left:70px; right:70px; top:{zt}px; height:{1235 - zt}px; overflow:hidden; z-index:30; }}"
        hl_lines = _lines_for(ctx, 2, 3)
    rot = -1.3 if ctx.hl and len(ctx.hl) % 2 else 1.1
    css = base_css(ctx) + f"""
    .brand {{ top:64px; left:70px; color:{ink}; }}
    .sh-kick {{ position:absolute; top:66px; right:70px; color:{mix(ink, p.ground, 0.25)}; z-index:40; }}
    .sheet {{ position:absolute; left:{px - rim}px; top:{py - rim}px; width:{pw + 2 * rim}px; height:{ph + 2 * rim}px; transform:rotate({rot}deg); filter:{_shadow(1.1, 2)}; z-index:10; }}
    .sheet .rim {{ position:absolute; inset:0; background:{paper}; clip-path:{rim_poly}; }}
    .sheet .rim::after {{ content:""; position:absolute; inset:0; background:{_noise_css(0.05, 1.1)}; mix-blend-mode:multiply; }}
    .sheet .art {{ position:absolute; left:{rim}px; top:{rim}px; width:{pw}px; height:{ph}px; clip-path:{img_poly}; }}
    .sheet .art img {{ object-position:{ctx.obj_pos}; }}
    {hl_css}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.015em', color=ink)} }}
    {_meta_row(ctx, mix(ink, p.ground, 0.25))[0]}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="sh-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="sheet"><div class="rim"></div><figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(hl_lines, 56)}>{esc(ctx.hl)}</h1></div>
    {_meta_row(ctx, mix(ink, p.ground, 0.25))[1]}
    """
    return css, body


# ---------------------------------------------------------------------------
# 2. Leaf cut paper: painting in a leaf (two opposite corners rounded) on stacked sheets
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. Vesica lens: pointed almond window, orientation follows the artwork
# ---------------------------------------------------------------------------


def _lens_path(w: float, h: float, horizontal: bool) -> str:
    if horizontal:
        rr = (w * w / 4 + h * h / 4) / h
        return f"M0,{h/2:.1f} A{rr:.1f},{rr:.1f} 0 0 1 {w:.1f},{h/2:.1f} A{rr:.1f},{rr:.1f} 0 0 1 0,{h/2:.1f}Z"
    rr = (h * h / 4 + w * w / 4) / w
    return f"M{w/2:.1f},0 A{rr:.1f},{rr:.1f} 0 0 1 {w/2:.1f},{h:.1f} A{rr:.1f},{rr:.1f} 0 0 1 {w/2:.1f},0Z"


def sh_vesica_lens(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    horizontal = ctx.ar >= 1.15
    ink = best_ink(p.ground)[0]
    size = hl_size(ctx.hl, 158, 58, ctx.font_scale, ref_chars=14)
    lines = _lines_for(ctx, 2, 3)
    zone_h = int(lines * size * 1.0 + 24)
    lines = 2 if len(ctx.hl) <= 40 else 3
    if horizontal:
        lw, lh = fit_box(ctx.ar * 0.86, W - 100, 640)
        lw = min(W - 90, int(lw * 1.0))
        lh = int(lw / (ctx.ar * 0.86))
        lh = min(lh, 700)
        lx, ly = (W - lw) // 2, 190
        zt = ly + lh + 70
        zone = f".hl-zone {{ position:absolute; left:70px; right:70px; top:{zt}px; height:{1235 - zt}px; overflow:hidden; z-index:30; text-align:center; }}"
    else:
        zt = 130
        zone = f".hl-zone {{ position:absolute; left:70px; right:70px; top:{zt}px; height:{zone_h}px; overflow:hidden; z-index:30; text-align:center; }}"
        avail = 1230 - (zt + zone_h + 20)
        lw, lh = fit_box(ctx.ar * 0.92, W - 200, avail)
        lx, ly = (W - lw) // 2, 1230 - lh
    path = _lens_path(lw, lh, horizontal)
    off = 22
    rings = "".join(
        f'<svg class="ring" width="{lw + 2*k}" height="{lh + 2*k}" viewBox="{-k} {-k} {lw + 2*k} {lh + 2*k}" '
        f'style="left:{lx - k}px;top:{ly - k}px;"><path d="{_lens_offset(lw, lh, horizontal, k)}" fill="none" stroke="{_art_accent(ctx)}" stroke-width="{2 if k > 20 else 3}" /></svg>'
        for k in (30, 54)
    )
    css = base_css(ctx) + f"""
    .brand {{ top:64px; left:50%; transform:translateX(-50%); color:{ink}; }}
    .ring {{ position:absolute; z-index:4; overflow:visible; }}
    .lens-back {{ position:absolute; left:{lx + off}px; top:{ly + off}px; width:{lw}px; height:{lh}px; background:{_art_accent(ctx)}; clip-path:path('{path}'); z-index:6; }}
    .lens {{ position:absolute; left:{lx}px; top:{ly}px; width:{lw}px; height:{lh}px; z-index:10; filter:{_shadow(0.9, 1)}; }}
    .lens .in {{ width:100%; height:100%; clip-path:path('{path}'); background:{p.surface}; }}
    .lens img {{ display:block; width:100%; height:100%; object-fit:cover; object-position:{ctx.obj_pos}; }}
    {zone}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em', color=ink)} }}
    .sh-meta-l {{ position:absolute; left:64px; bottom:56px; color:{muted(ink, p.ground)}; z-index:40; max-width:300px; }}
    .sh-meta-r {{ position:absolute; right:64px; bottom:56px; color:{muted(ink, p.ground)}; z-index:40; text-align:right; max-width:300px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    {rings}
    <div class="lens-back"></div>
    <div class="lens"><div class="in"><img src="{ctx.assets.main_uri}" alt="" /></div></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(lines, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="sh-meta-l meta" data-role="meta">{esc(ctx.credit)}</div>
    <div class="sh-meta-r meta" data-role="meta">{esc(ctx.museum)}</div>
    """
    return css, body


def _lens_offset(w: float, h: float, horizontal: bool, k: float) -> str:
    W2, H2 = w + 2 * k, h + 2 * k
    if horizontal:
        rr = (W2 * W2 / 4 + H2 * H2 / 4) / H2
        return (f"M{-k:.1f},{h/2:.1f} A{rr:.1f},{rr:.1f} 0 0 1 {w + k:.1f},{h/2:.1f} "
                f"A{rr:.1f},{rr:.1f} 0 0 1 {-k:.1f},{h/2:.1f}Z")
    rr = (H2 * H2 / 4 + W2 * W2 / 4) / W2
    return (f"M{w/2:.1f},{-k:.1f} A{rr:.1f},{rr:.1f} 0 0 1 {w/2:.1f},{h + k:.1f} "
            f"A{rr:.1f},{rr:.1f} 0 0 1 {w/2:.1f},{-k:.1f}Z")


# ---------------------------------------------------------------------------
# 4. Pebble blob: organic squircle window with an offset accent twin
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Accordion fold: the painting printed across a zigzag folded sheet
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. Arched headline: type follows elliptical arcs hugging an oval window
# ---------------------------------------------------------------------------

_FIT_JS = """
<script>
(function () {
  function fit() {
    var nodes = document.querySelectorAll('text.sh-arc');
    var sizes = [];
    nodes.forEach(function (t) {
      var tp = t.querySelector('textPath');
      var L = parseFloat(t.getAttribute('data-arc'));
      var fs = parseFloat(t.getAttribute('data-max'));
      var mn = parseFloat(t.getAttribute('data-min'));
      t.style.fontSize = fs + 'px';
      var len = tp.getComputedTextLength();
      if (len > L * 0.94) { fs = Math.max(mn, fs * (L * 0.94) / len); t.style.fontSize = fs + 'px'; }
      sizes.push(fs);
    });
    if (sizes.length > 1) {
      var m = Math.min.apply(null, sizes);
      nodes.forEach(function (t) { t.style.fontSize = m + 'px'; });
    }
  }
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(fit); }
  window.addEventListener('load', fit);
})();
</script>
"""


# ---------------------------------------------------------------------------
# 7. Glass pillar: a frosted glass slab beside the subject refracts the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Scallop valance: nested scalloped paper layers hang from the top edge
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. Torn band: strips of torn paper collaged across a full-bleed painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 10. Hex cluster: the painting broken across a honeycomb silhouette
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 11. Corridor frames: nested paper frames recede to the plate, one headline line per band
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 12. Pearl cameo: linen ground, bevelled oval frame ringed with pearls, pressed headline plaque
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. Paper moon: every word of text sits inside one disc placed in the calm part of the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 14. Perforated stamp: the plate as a postage-style stamp with real perforations
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 15. Quarter tiles: a grid of rounded tiles whose rounded corner turns away from the subject
# ---------------------------------------------------------------------------


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "sh_deckled_sheet": sh_deckled_sheet,
    "sh_vesica_lens": sh_vesica_lens,
}
