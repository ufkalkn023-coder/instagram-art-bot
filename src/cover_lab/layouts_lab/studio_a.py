"""Phase 6.1 prototype studio A: TYPE AS ARCHITECTURE.

Experimental typography that behaves like built matter: extruded and folded letterforms,
letters that cast shadows or are carved out of sampled colour fields, translucent planes of
type in perspective, type that passes behind and in front of the painting's subject.

Every engine follows the ``layouts_editorial`` contract (``ctx -> (css, body_html)``) and
derives its geometry from the artwork aspect ratio, focal point and headline length.
Decorative copies of the headline (shadows, extrusions, folded panels) are registered as
``data-sync-mirror`` of the real headline so the Chromium auto-fit keeps them in register.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.cover_lab.layouts_editorial import (
    EditorialContext,
    _display_rule,
    balanced_lines,
    base_css,
    esc,
    fit_box,
    hl_attrs,
    luminance,
    mix,
    muted,
    word_groups,
    W,
)

_LIGHT = "#FAF7F0"
_DARK = "#111214"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _focal(ctx: EditorialContext) -> tuple[float, float]:
    fx, fy = ctx.profile.focal_xy
    return round(fx * 100) / 100.0, round(fy * 100) / 100.0


def _cover(ctx: EditorialContext, bw: float, bh: float) -> tuple[float, float, float, float]:
    """Image size and offset of ``object-fit:cover`` + ``object-position:ctx.obj_pos`` in a box."""
    fx, fy = _focal(ctx)
    if ctx.ar > bw / bh:
        ih = bh
        iw = bh * ctx.ar
    else:
        iw = bw
        ih = bw / ctx.ar
    return iw, ih, (bw - iw) * fx, (bh - ih) * fy


def _paint_fill(ctx: EditorialContext, box: tuple[float, float, float, float], el_xy: tuple[float, float],
                uri: str | None = None) -> str:
    """CSS that fills an element's glyphs with the painting exactly as it sits in ``box``."""
    bx, by, bw, bh = box
    iw, ih, ox, oy = _cover(ctx, bw, bh)
    ex, ey = el_xy
    return (
        f"background-image:url('{uri or ctx.assets.main_uri}'); background-repeat:no-repeat; "
        f"background-size:{iw:.1f}px {ih:.1f}px; background-position:{bx + ox - ex:.1f}px {by + oy - ey:.1f}px; "
        "-webkit-background-clip:text; background-clip:text; color:transparent; -webkit-text-fill-color:transparent;"
    )


def _lines_for(text: str, short: int = 11, mid: int = 26) -> int:
    n = len(text.strip())
    words = len(text.split())
    if n <= short or words == 1:
        return 1 if words == 1 or n <= 8 else 2
    if n <= mid:
        return 2
    return 3


# Average advance width per character (em) of the bundled display families; used to size a
# line so it fills a measure before the auto-fit fine-tunes it.
_CHAR_EM = {
    "Anton": 0.47, "Bebas Neue": 0.42, "Barlow Condensed": 0.46, "Oswald": 0.53, "Archivo Black": 0.74,
    "Syne": 0.76, "Unbounded": 0.82, "Space Grotesk": 0.62, "Space Mono": 0.62, "Fraunces": 0.58,
    "Instrument Serif": 0.44, "Playfair Display": 0.56, "Bodoni Moda": 0.56, "Cormorant Garamond": 0.48,
    "DM Serif Display": 0.54, "Gloock": 0.56, "Inter": 0.6, "IBM Plex Sans": 0.6, "Hanken Grotesk": 0.58,
}


_FONT_DIR = Path(__file__).resolve().parents[3] / "assets" / "cover_lab" / "fonts"
_VAR_FILES = {
    "Bodoni Moda": "BodoniModa-Variable.ttf", "Cormorant Garamond": "CormorantGaramond-Variable.ttf",
    "Playfair Display": "PlayfairDisplay-Variable.ttf", "Syne": "Syne-Variable.ttf",
    "Space Grotesk": "SpaceGrotesk-Variable.ttf", "Oswald": "Oswald-Variable.ttf", "Fraunces": "Fraunces-Variable.ttf",
}
_STATIC_FILES = {
    ("Barlow Condensed", 600): "BarlowCondensed-SemiBold.ttf", ("Barlow Condensed", 700): "BarlowCondensed-Bold.ttf",
    ("Barlow Condensed", 800): "BarlowCondensed-ExtraBold.ttf", ("Space Mono", 700): "SpaceMono-Bold.ttf",
    ("Space Mono", 400): "SpaceMono-Regular.ttf", ("IBM Plex Mono", 500): "IBMPlexMono-Medium.ttf",
}
_FONT_CACHE: dict[tuple[str, int], Any] = {}


def _font(family: str, weight: int) -> Any:
    key = (family, weight)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    font = None
    try:
        from PIL import ImageFont

        if family in _VAR_FILES:
            font = ImageFont.truetype(str(_FONT_DIR / _VAR_FILES[family]), 100)
            try:
                axes = font.get_variation_axes()
                vals = []
                for ax in axes:
                    name = ax.get("name", b"")
                    name = name.decode() if isinstance(name, bytes) else str(name)
                    vals.append(max(ax["minimum"], min(ax["maximum"], weight)) if "eight" in name else ax.get("default", ax["minimum"]))
                font.set_variation_by_axes(vals)
            except Exception:  # noqa: BLE001
                pass
        else:
            fname = _STATIC_FILES.get(key) or f"{family.replace(' ', '')}-Regular.ttf"
            path = _FONT_DIR / fname
            if not path.is_file() and family == "Barlow Condensed":
                path = _FONT_DIR / "BarlowCondensed-Bold.ttf"
            if path.is_file():
                font = ImageFont.truetype(str(path), 100)
    except Exception:  # noqa: BLE001 - fall back to the width table
        font = None
    _FONT_CACHE[key] = font
    return font


def _text_w(ctx: EditorialContext, text: str, size: float, *, family: str | None = None, weight: int | None = None,
            upper: bool | None = None, track_em: float | None = None) -> float:
    """Advance width in px of one line of ``text`` in the display face (or ``family``)."""
    fam = family or ctx.typo.display_family
    wt = weight or (ctx.disp_weight if family is None else 400)
    up = ctx.typo.display_uppercase if upper is None else upper
    tr = float(ctx.typo.display_tracking_em if track_em is None else track_em)
    t = text.upper() if up else text
    font = _font(fam, int(wt))
    if font is not None:
        w100 = float(font.getlength(t))
    else:
        w100 = len(t) * 100 * _CHAR_EM.get(fam, 0.6) * (1.12 if up else 1.0)
    return w100 * size / 100.0 + tr * size * max(0, len(t) - 1)


def _fit_px(ctx: EditorialContext, text: str, measure: float, max_px: int, min_px: int = 56, *,
            track_em: float | None = None, family: str | None = None, weight: int | None = None,
            upper: bool | None = None) -> int:
    """Size at which ``text`` (one line) fills ``measure`` px, measured from the real font file."""
    w = _text_w(ctx, text.strip() or "M", 100, family=family, weight=weight, upper=upper, track_em=track_em)
    size = measure * 100.0 / max(1.0, w)
    return int(max(min_px, min(max_px, size) * ctx.font_scale))


def _fit_lines_px(ctx: EditorialContext, lines: list[str], measure: float, max_px: int, min_px: int = 56, **kw: Any) -> int:
    """Largest size at which every line fits ``measure`` (the widest line decides)."""
    return min(_fit_px(ctx, ln, measure, max_px, min_px, **kw) for ln in lines)


def _br(lines: list[str]) -> str:
    return "<br/>".join(esc(x) for x in lines)


def _paint_lum(ctx: EditorialContext) -> float:
    sw = list(ctx.profile.pigment_swatches or ())
    if not sw:
        return 0.45
    return sum(luminance(s) for s in sw) / len(sw)


# ---------------------------------------------------------------------------
# 1. Block extrusion: painting and headline built as solid blocks sharing one light
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. Cast-shadow wall: letters stand on a ledge and throw long shadows over the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. Folded strip: the headline printed on a zigzag-folded paper strip; letters fold
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. Glass planes: word groups on stacked frosted planes in perspective over the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Carved field: a slab of sampled colour covers the lower painting; letters are cut through
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. Depth sandwich bands: one type band behind the subject, the next in front of it
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Axis frame: the headline runs round the painting on three reading axes
# ---------------------------------------------------------------------------


def ty_axis_frame(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    groups = word_groups(ctx.hl, 3)
    top_t = groups[0]
    side_t = groups[1] if len(groups) > 1 else ""
    bot_t = groups[2] if len(groups) > 2 else ""
    gap = 26
    st = sb = sr = 120
    pw = ph = 0
    for _ in range(3):
        avail_w = W - 2 * 60 - (sr + gap if side_t else 0)
        avail_h = 1236 - 124 - (st * 0.8 + gap) - ((sb * 0.8 + gap) if bot_t else 70)
        pw, ph = fit_box(ctx.ar, avail_w, avail_h)
        st = _fit_px(ctx, top_t, pw + (sr + gap if side_t else 0), 190, 60)
        sr = _fit_px(ctx, side_t, ph, 170, 60) if side_t else 0
        sb = _fit_px(ctx, bot_t, pw, 170, 60) if bot_t else 0
    top_h = int(st * 0.86) + 6
    bot_h = int(sb * 0.86) + 6 if bot_t else 0
    block_w = pw + (gap + int(sr * 0.9) if side_t else 0)
    block_h = top_h + gap + ph + (gap + bot_h if bot_t else 0)
    bx = (W - block_w) // 2
    by = int(max(118, (124 + 1236 - block_h) / 2))
    px, py = bx, by + top_h + gap
    side_x = px + pw + gap
    side_html = (
        f'<div class="side-zone"><h1 class="side" {hl_attrs(1, 56)}>{esc(side_t)}</h1></div>' if side_t else ""
    )
    bot_html = (
        f'<div class="bot-zone"><h1 class="bot" {hl_attrs(1, 56)}>{esc(bot_t)}</h1></div>' if bot_t else ""
    )
    meta_top = py + ph + gap + (bot_h + 24 if bot_t else 0)
    css = base_css(ctx) + f"""
    .brand {{ top:54px; left:60px; color:{p.ink}; }}
    .kick {{ position:absolute; top:56px; right:60px; color:{p.muted_ink}; }}
    .top-zone {{ position:absolute; left:{bx}px; width:{block_w}px; top:{by}px; height:{top_h + 8}px; overflow:hidden; display:flex; align-items:flex-end; }}
    .top {{ {_display_rule(ctx, st, lh=0.86, track='-0.01em', color=p.ink)} white-space:nowrap; }}
    .art {{ position:absolute; left:{px}px; top:{py}px; width:{pw}px; height:{ph}px; overflow:hidden; }}
    .side-zone {{ position:absolute; left:{side_x}px; top:{py}px; width:{int(sr * 0.95) + 8}px; height:{ph}px; overflow:hidden; }}
    .side {{ {_display_rule(ctx, sr or 60, lh=0.86, track='-0.01em', color=p.accent)} writing-mode:vertical-rl; white-space:nowrap; max-height:{ph}px; }}
    .bot-zone {{ position:absolute; left:{px}px; width:{pw}px; top:{py + ph + gap}px; height:{bot_h + 8}px; overflow:hidden; display:flex; justify-content:flex-end; }}
    .bot {{ {_display_rule(ctx, sb or 60, lh=0.86, track='-0.01em', color=p.ink)} white-space:nowrap; }}
    .leg {{ position:absolute; left:{max(24, px - 44)}px; top:{py}px; height:{ph}px; writing-mode:vertical-rl; transform:rotate(180deg); color:{p.muted_ink}; white-space:nowrap; overflow:hidden; font-size:17px; }}
    .foot {{ position:absolute; left:{px}px; width:{max(pw, 420)}px; top:{min(1290, meta_top)}px; color:{p.muted_ink}; }}
    """
    leg = "" if px - 44 < 24 else f'<div class="leg mono" data-role="meta">{esc(ctx.accession)}</div>'
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="top-zone"><h1 class="top" {hl_attrs(1, 56)}>{esc(top_t)}</h1></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    {side_html}{bot_html}{leg}
    <div class="foot meta" data-role="meta">{esc(ctx.credit)}, {esc(ctx.museum)}</div>
    """
    return css, body


# ---------------------------------------------------------------------------
# 8. Typeset painting: the work enlarged as a wall of its own headline, the plate in front
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. Colonnade: every letter stands on its own pillar; the painting shows between them
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 10. Slit weave: type ribbons are threaded through slits in the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 11. Lens letters: glass capitals that magnify the part of the painting they cross
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 12. Type ring: a band of type circles the subject, behind it at the back, in front at the front
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. Monument initial: a giant cropped capital passes over the painting like tinted glass
# ---------------------------------------------------------------------------


_STOP = {"a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "as", "with", "by", "from", "is"}


def _deep_swatch(ctx: EditorialContext, ground: str) -> str:
    """A deep colour sampled from the painting (its most chromatic swatch, darkened until it
    stands clear of the ground), so the cover's colour always comes from the work itself."""
    sw = [c for c in (ctx.profile.pigment_swatches or ()) if isinstance(c, str) and c.startswith("#")]
    if not sw:
        return mix(ctx.palette.ink, ground, 0.1)
    base = max(sw, key=lambda c: (_sat(c) * 1.4 + (0.5 - abs(luminance(c) - 0.35))))
    col = base
    for _ in range(12):
        if abs(luminance(col) - luminance(ground)) >= 0.42:
            break
        col = mix(col, "#000000", 0.14) if luminance(ground) > 0.45 else mix(col, "#FFFFFF", 0.14)
    return col


def _sat(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    mx, mn = max(r, g, b), min(r, g, b)
    return 0.0 if mx <= 0 else (mx - mn) / mx


def ty_monument_initial(ctx: EditorialContext) -> tuple[str, str]:
    """A giant cropped initial stands strictly behind the plate, like a drop cap cut in stone.

    The letter is measured from the font file and placed so its right edge tucks a third of the
    way behind the plate, whatever the glyph width; its colour is a deep pigment of the work.
    """
    p = ctx.palette
    words = ctx.hl.split()
    first = next((w for w in words if w.lower().strip(",:;'") not in _STOP), words[0])
    glyph = next((c for c in first if c.isalpha()), "A").upper()
    m = 64
    g_size = 1500
    if ctx.ar >= 1.15:
        aw, ah = fit_box(ctx.ar, 700, 560)
        ax, ay = W - m - aw, 236
    else:
        aw, ah = fit_box(ctx.ar, 600, 700)
        ax, ay = W - m - aw, 150
    gw = _text_w(ctx, glyph, g_size, upper=True, track_em=0)
    # Right edge of the letter tucks 30% behind the plate.
    # Wide letters (C, O, W) stay anchored on the left edge so their bowl remains legible.
    gx = int(max(ax + 0.30 * aw - gw, -0.12 * gw))
    gy = -int(g_size * 0.20)
    hl_top = max(ay + ah + 54, 780)
    hl_body = hl_top + 48
    n_lines = _lines_for(ctx.hl, 12, 24)
    lines = balanced_lines(ctx.hl, n_lines)
    size = _fit_lines_px(ctx, lines, W - 2 * m - 40, 150, 60)
    deep = _deep_swatch(ctx, p.ground)
    css = base_css(ctx) + f"""
    .glyph {{ position:absolute; left:{gx}px; top:{gy}px; font-family:{ctx.disp}; font-weight:{ctx.disp_weight}; font-size:{g_size}px; line-height:1; color:{deep}; z-index:2; white-space:nowrap; text-transform:uppercase; }}
    .art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:5; box-shadow:0 24px 48px rgba(0,0,0,0.28), 0 3px 8px rgba(0,0,0,0.16); }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .panel {{ position:absolute; left:0; right:0; top:{hl_top - 34}px; bottom:0; background:{p.ground}; z-index:8; }}
    .rule {{ position:absolute; left:{m}px; right:{m}px; top:{hl_top - 34}px; height:6px; background:{deep}; z-index:9; }}
    .brand {{ top:{hl_top + 2}px; left:{m}px; color:{p.ink}; z-index:20; }}
    .kick {{ position:absolute; right:{m}px; top:{hl_top + 2}px; color:{p.muted_ink}; z-index:20; font-size:18px; }}
    .hl-zone {{ position:absolute; left:{m}px; right:{m}px; top:{hl_body}px; height:{1226 - hl_body}px; overflow:hidden; z-index:10; }}
    .hl {{ {_display_rule(ctx, size, lh=0.95, track='-0.01em', color=p.ink)} }}
    .foot {{ position:absolute; left:{m}px; right:{m}px; bottom:42px; display:flex; justify-content:space-between; gap:30px; color:{p.muted_ink}; z-index:10; font-size:20px; }}
    """
    body = f"""
    <div class="glyph" aria-hidden="true">{esc(glyph)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="panel"></div><div class="rule"></div>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(n_lines, 58)}>{_br(lines)}</h1></div>
    <div class="foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# 14. Fan echo: the headline sweeps up behind the painting in a fan of outlined echoes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 15. Mirror floor: painting and headline stand on a dark glossy floor and reflect in it
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 16. Gallery floor: the headline lies on the floor in perspective, the painting hangs above
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 17. Plinth inscription: the painting stands on a stone plinth; the headline is cut into it
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 18. Hanging letters: each capital hangs on its own thread above the painting and sways
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 19. Banner drapes: word groups hang as vertical exhibition banners in front of the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 20. Word vessel: one giant word carries the whole painting; the plate and full headline follow
# ---------------------------------------------------------------------------


def _region_lum(ctx: EditorialContext, box: tuple[float, float, float, float]) -> Any:
    """Luminance (0..1) of the painting as it is drawn ``cover`` into a canvas box."""
    try:
        from urllib.parse import unquote, urlparse

        import numpy as np
        from PIL import Image

        path = unquote(urlparse(str(ctx.assets.main_uri)).path)
        _bx, _by, bw, bh = box
        iw, ih, ox, oy = _cover(ctx, bw, bh)
        with Image.open(path) as im:
            g = im.convert("L")
            sx, sy = g.width / iw, g.height / ih
            crop = g.crop((int(-ox * sx), int(-oy * sy), int((-ox + bw) * sx), int((-oy + bh) * sy)))
            crop.thumbnail((400, 400))
            return np.asarray(crop, dtype=np.float32) / 255.0
    except Exception:  # noqa: BLE001 - the solid fallback is always safe
        return None


def ty_word_vessel(ctx: EditorialContext) -> tuple[str, str]:
    """One keyword (at most 9 letters) carries the painting; plate and full headline follow.

    Neutral ground and ink only. The painting fill is used only where its pixels stand clear of
    the ground; a pale or ground-toned crop falls back to solid ink so the masthead never breaks up.
    """
    p = ctx.palette
    m = 52
    words = [w.strip(",:;.'") for w in ctx.hl.split()]
    content = [w for w in words if w.lower() not in _STOP and len(w) >= 3] or words
    fitting = [w for w in content if len(w) <= 9]
    vessel = max(fitting, key=len) if fitting else min(content, key=len)
    v_size = _fit_px(ctx, vessel, W - 2 * m, 470, 170, family="Anton", weight=400, upper=True, track_em=-0.01)
    v_h = int(v_size * 0.84)
    vy = 120
    pl = _paint_lum(ctx)
    # Neutral paper or neutral black, never the palette's vivid ground.
    dark = pl > 0.42
    if dark:
        field = p.ground if luminance(p.ground) < 0.12 and _sat(p.ground) < 0.25 else "#121110"
        txt = "#F3EFE7"
    else:
        field = p.ground if luminance(p.ground) > 0.78 and _sat(p.ground) < 0.12 else "#F3EFE7"
        txt = "#141312"
    vbox = (m, vy, W - 2 * m, v_h)
    lum = _region_lum(ctx, vbox)
    close = 1.0 if lum is None else float((abs(lum - luminance(field)) < 0.24).mean())
    # A pale, nearly colourless crop (ink on paper) reads as dirty grey inside the letters.
    pale = lum is not None and float(lum.mean()) > 0.5 and float(ctx.profile.saturation_mean or 0.0) < 0.2
    use_paint = close < 0.3 and not pale
    if use_paint:
        fill = _paint_fill(ctx, vbox, (m, vy)) + " filter:url(#tyRim);"
    else:
        fill = f"color:{txt};"
    n_lines = _lines_for(ctx.hl, 14, 28)
    lines = balanced_lines(ctx.hl, n_lines)
    below = vy + v_h + 44
    edge = mix(txt, field, 0.25)
    if ctx.ar >= 0.9:
        aw, ah = fit_box(ctx.ar, W - 2 * m, min(540, 1236 - below - 36 - 230))
        ax, ay = W - m - aw, below
        col_l, col_w, hl_y = m, W - 2 * m, below + ah + 40
        size = _fit_lines_px(ctx, lines, col_w * 0.9, 110, 56)
        align = "flex-start"
        zone_h = 1232 - hl_y
        rule_y = hl_y - 22
    else:
        aw, ah = fit_box(ctx.ar, 540, 1232 - below)
        ax, ay = W - m - aw, below
        col_l, col_w = m, W - 2 * m - aw - 40
        size = _fit_lines_px(ctx, lines, col_w, 96, 56)
        # The headline column locks to the plate's lower edge; the rule caps it.
        hl_y = below + 30
        zone_h = ay + ah - hl_y
        align = "flex-end"
        rule_y = below
    css = base_css(ctx) + f"""
    .canvas {{ background:{field} !important; }}
    .vz {{ position:absolute; left:{m}px; top:{vy}px; width:{W - 2 * m}px; height:{v_h + 20}px; overflow:hidden; }}
    .vw {{ font-family:"Anton", sans-serif; font-weight:400; font-size:{v_size}px; line-height:0.84; letter-spacing:-0.01em; text-transform:uppercase; white-space:nowrap; {fill} }}
    .brand {{ top:54px; left:{m}px; color:{txt}; }}
    .kick {{ position:absolute; top:55px; right:{m}px; color:{muted(txt, field)}; font-size:18px; }}
    .art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; }}
    .rule {{ position:absolute; left:{col_l}px; top:{rule_y}px; width:{col_w}px; height:3px; background:{txt}; }}
    .hl-zone {{ position:absolute; left:{col_l}px; top:{hl_y}px; width:{col_w}px; height:{zone_h}px; overflow:hidden; display:flex; flex-direction:column; justify-content:{align}; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em', color=txt)} }}
    .foot {{ position:absolute; left:{m}px; right:{m}px; bottom:38px; display:flex; justify-content:space-between; gap:30px; color:{muted(txt, field)}; font-size:20px; }}
    """
    body = f"""
    <svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
      <filter id="tyRim" x="-2%" y="-4%" width="104%" height="108%" color-interpolation-filters="sRGB">
        <feMorphology in="SourceAlpha" operator="dilate" radius="1.5" result="dil"/>
        <feComposite in="dil" in2="SourceAlpha" operator="out" result="ring"/>
        <feFlood flood-color="{edge}"/>
        <feComposite in2="ring" operator="in" result="edge"/>
        <feMerge><feMergeNode in="SourceGraphic"/><feMergeNode in="edge"/></feMerge>
      </filter></defs></svg>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="vz" aria-hidden="true"><div class="vw">{esc(vessel)}</div></div>
    <div class="rule"></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(n_lines + 1, 56)}>{_br(lines)}</h1></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "ty_axis_frame": ty_axis_frame,
    "ty_monument_initial": ty_monument_initial,
    "ty_word_vessel": ty_word_vessel,
}
