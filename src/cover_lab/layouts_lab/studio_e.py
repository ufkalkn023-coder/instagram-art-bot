"""Phase 6.1 prototype studio E: bold art direction (image-dominant magazine and art-book covers).

Every engine derives its geometry from the artwork (aspect, focal point, sampled pigments)
and the copy length. Colour fields are punched up from the painting's own swatches, text only
sits on solid / sampled fields, and each headline lives in a fixed overflow-hidden zone.
"""

from __future__ import annotations

import colorsys
import math
from typing import Any, Callable

from src.cover_lab.design_system import hex_to_rgb, rgb_to_hex
from src.cover_lab.layouts_editorial import (
    EditorialContext, W, H, _display_rule, base_css, esc, fit_box,
    detail_box, hl_attrs, hl_size, luminance, mix, muted, readable_field, saturation, sorted_swatches,
)

_LIGHT = "#FAF7F0"
_DARK = "#111214"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _rgba(hex_color: str, a: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"rgba({int(r)},{int(g)},{int(b)},{a})"


def _punch(hex_color: str, s_min: float = 0.5, v_lo: float = 0.34, v_hi: float = 0.84) -> str:
    """Keep the hue of a sampled pigment but make it a confident print colour."""
    r, g, b = (c / 255.0 for c in hex_to_rgb(hex_color))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s > 0.10:
        s = min(1.0, max(s * 1.35, s_min))
    v = min(v_hi, max(v_lo, v))
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return rgb_to_hex((r * 255, g * 255, b * 255))


def _tones(ctx: EditorialContext) -> tuple[list[str], str, str, str]:
    """(sorted swatches, punched vivid, deep shadow tone, pale light tone) sampled from the painting."""
    sw = sorted_swatches(ctx)
    vivid_src = max(sw, key=lambda s: saturation(s) * (0.35 + luminance(s)))
    vivid = _punch(vivid_src)
    deep = mix(sw[0], "#000000", 0.5)
    pale = mix(sw[-1], "#FFFFFF", 0.45)
    return sw, vivid, deep, pale


def _crop(ctx: EditorialContext, bw: float, bh: float, z: float = 1.0, tx: float | None = None,
          ty: float | None = None, src: tuple[float, float] | None = None, keep: bool = False) -> dict[str, float]:
    """Cover-fit the artwork into ``bw x bh`` at zoom ``z`` with ``src`` (default: focal point) landing on (tx, ty)."""
    fx, fy = src or ctx.profile.focal_xy
    tx = fx if tx is None else tx
    ty = fy if ty is None else ty
    try:
        safe = float(ctx.profile.max_safe_zoom)
    except (TypeError, ValueError):
        safe = 1.0
    z = max(1.0, min(z, max(1.0, safe)))
    if ctx.ar > bw / bh:
        ih = bh * z
        iw = ih * ctx.ar
    else:
        iw = bw * z
        ih = iw / ctx.ar
    left = tx * bw - fx * iw
    top = ty * bh - fy * ih
    if keep:  # nudge the crop so the primary detail box stays inside the frame whenever it fits
        x0, y0, x1, y1 = detail_box(ctx.profile, 0)
        if (y1 - y0) * ih <= bh:
            top = -y0 * ih if top + y0 * ih < 0 else (bh - y1 * ih if top + y1 * ih > bh else top)
        if (x1 - x0) * iw <= bw:
            left = -x0 * iw if left + x0 * iw < 0 else (bw - x1 * iw if left + x1 * iw > bw else left)
    left = min(0.0, max(bw - iw, left))
    top = min(0.0, max(bh - ih, top))
    return {"iw": iw, "ih": ih, "left": left, "top": top, "z": z}


def _img(ctx: EditorialContext, bw: float, bh: float, z: float = 1.0, tx: float | None = None,
         ty: float | None = None, extra: str = "", src: tuple[float, float] | None = None,
         keep: bool = False) -> str:
    c = _crop(ctx, bw, bh, z, tx, ty, src, keep)
    return (f'<img src="{ctx.assets.main_uri}" alt="" style="position:absolute; left:{c["left"]:.1f}px; '
            f'top:{c["top"]:.1f}px; width:{c["iw"]:.1f}px; height:{c["ih"]:.1f}px; max-width:none; {extra}" />')


def _bbox_rot(w: float, h: float, deg: float) -> tuple[float, float]:
    a = math.radians(abs(deg))
    return w * math.cos(a) + h * math.sin(a), w * math.sin(a) + h * math.cos(a)


# ---------------------------------------------------------------------------
# 1. Masthead cover: full-bleed hero, giant ARTFOLIO masthead, cover lines, headline block
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. Tilt bleed: the painting rotated into a diagonal, bleeding off the corner of a colour field
# ---------------------------------------------------------------------------


def ad_tilt_bleed(ctx: EditorialContext) -> tuple[str, str]:
    _sw, vivid, deep, _pale = _tones(ctx)
    fld, ink = readable_field(vivid, 64)
    deg = -3.5
    zone_h = 280
    bw, bh = fit_box(ctx.ar, 900, 730)
    rw, rh = _bbox_rot(bw + 20, bh + 20, deg)
    cx, cy = W - 56 - rw / 2, H - 50 - rh / 2
    room_left = cx - rw / 2
    side_meta = room_left >= 300
    size = hl_size(ctx.hl, 190, 58, ctx.font_scale, ref_chars=15)
    meta_css = (f".meta-blk {{ position:absolute; left:64px; bottom:70px; width:{int(room_left - 96)}px; color:{ink}; }}" if side_meta else
                f".meta-blk {{ position:absolute; left:64px; right:64px; top:{128 + zone_h + 12}px; color:{ink}; display:flex; gap:28px; flex-wrap:wrap; }}")
    css = base_css(ctx) + f"""
    .canvas {{ background:{fld} !important; }}
    .brand {{ left:64px; top:62px; color:{ink}; }}
    .kick {{ position:absolute; right:64px; top:62px; color:{muted(ink, fld)}; text-align:right; }}
    .hl-zone {{ position:absolute; left:64px; top:128px; width:900px; height:{zone_h}px; overflow:hidden; display:flex; align-items:flex-start; }}
    .hl {{ {_display_rule(ctx, size, lh=0.92, track='-0.015em', color=ink)} }}
    {meta_css}
    .meta-blk div {{ margin-bottom:6px; font-size:24px; line-height:1.25; }}
    .tilt {{ position:absolute; left:{cx - bw / 2:.1f}px; top:{cy - bh / 2:.1f}px; width:{bw}px; height:{bh}px; transform:rotate({deg}deg); overflow:hidden; box-shadow:0 26px 48px {_rgba(deep, .4)}, 0 0 0 10px {_LIGHT}; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="meta-blk meta"><div data-role="meta">{esc(ctx.credit)}</div><div data-role="meta">{esc(ctx.museum)}</div></div>
    <figure class="tilt">{_img(ctx, bw, bh)}</figure>
    """
    return css, body

# ---------------------------------------------------------------------------
# 3. Slab stair: the headline as stepped solid colour slabs bleeding in from the left edge
# ---------------------------------------------------------------------------

_SLAB_BASES = {1: [210], 2: [230, 150], 3: [200, 124, 158], 4: [178, 112, 148, 96]}


# ---------------------------------------------------------------------------
# 4. Year window: dimmed full bleed with a giant numeral cut out as a bright window
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Column stack: tall painting beside a narrow solid column of stacked, extreme headline lines
# ---------------------------------------------------------------------------


def ad_column_stack(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    _sw, vivid, deep, _pale = _tones(ctx)
    fld, ink = readable_field(vivid, 66)
    colw = 372
    iw = W - colw
    size = hl_size(ctx.hl, 132, 56, ctx.font_scale, ref_chars=9)
    css = base_css(ctx) + f"""
    .canvas {{ background:{fld} !important; }}
    .imgbox {{ position:absolute; left:0; top:0; width:{iw}px; height:{H}px; overflow:hidden; }}
    .seam {{ position:absolute; left:{iw}px; top:0; width:12px; height:{H}px; background:{p.accent}; }}
    .brand {{ left:{iw + 40}px; top:56px; color:{ink}; }}
    .hl-zone {{ position:absolute; left:{iw + 38}px; top:132px; width:{colw - 62}px; height:900px; overflow:hidden; display:flex; align-items:flex-start; }}
    .hl {{ {_display_rule(ctx, size, lh=0.9, track='-0.01em', color=ink)} text-wrap:wrap; hyphens:none; }}
    .col-meta {{ position:absolute; left:{iw + 38}px; width:{colw - 62}px; bottom:56px; color:{ink}; display:flex; flex-direction:column; gap:10px; }}
    .col-meta .mono {{ color:{muted(ink, fld)}; font-size:17px; }}
    """
    body = f"""
    <figure class="imgbox">{_img(ctx, iw, H)}</figure><div class="seam"></div>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(9, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="col-meta meta"><div class="mono" data-role="meta">{esc(ctx.kicker)}</div><div data-role="meta">{esc(ctx.credit)}</div><div data-role="meta">{esc(ctx.museum)}</div></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# 6. Tape sash: a tilted ribbon of solid colour carrying the headline across a clean full bleed
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Corner notch: the painting bleeds on three sides; a rectangular notch bitten out of a corner
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Roundel glass: macro full bleed, frosted headline panel, a rotated roundel stamp
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. Pasted card: a macro crop with a tilted paper card bleeding off the edge and a "key" thumbnail
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 10. Perspective plane: the painting as a plane swung into perspective beside stacked type
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 11. Capsule tags: a rounded headline block with overlapping pill tags floating on the painting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 12. Focal reveal: the painting washed into one ink, with a true-colour window cut at its detail
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. Block stack: overlapping colour rectangles (all sampled) with the painting as the largest block
# ---------------------------------------------------------------------------


def ad_block_stack(ctx: EditorialContext) -> tuple[str, str]:
    _sw, vivid, deep, pale = _tones(ctx)
    ground, gink = readable_field(pale, 74)
    a_bg, a_ink = readable_field(vivid, 66)
    c_bg, c_ink = readable_field(deep, 74)
    d_bg, d_ink = readable_field(mix(vivid, deep, 0.45), 66)  # same hue family as the field block
    iw_, ih_ = (780, 560) if ctx.ar > 1.25 else (700, 790)
    b_left, b_top = (300, 250) if ctx.ar > 1.25 else (330, 210)
    numeral = ctx.year or "AF"
    size = hl_size(ctx.hl, 140, 56, ctx.font_scale, ref_chars=12)
    css = base_css(ctx) + f"""
    .canvas {{ background:{ground} !important; }}
    .A {{ position:absolute; left:0; top:0; width:700px; height:820px; background:{a_bg}; }}
    .brand {{ left:56px; top:56px; color:{a_ink}; }}
    .kick {{ position:absolute; left:56px; top:96px; color:{a_ink}; }}
    .cred {{ position:absolute; left:56px; top:150px; width:262px; color:{a_ink}; font-size:30px; line-height:1.15; font-family:{ctx.disp}; text-wrap:balance; hyphens:none; }}
    .B {{ position:absolute; left:{b_left}px; top:{b_top}px; width:{iw_}px; height:{ih_}px; overflow:hidden; box-shadow:18px 18px 0 {deep}; }}
    .C {{ position:absolute; left:0; top:850px; width:660px; height:500px; background:{c_bg}; }}
    .hl-zone {{ position:absolute; left:56px; top:52px; width:556px; height:350px; overflow:hidden; display:flex; align-items:flex-start; }}
    .hl {{ font-family:'Barlow Condensed','Inter',sans-serif; font-weight:700; text-transform:uppercase; font-size:{int(size * 1.1)}px; line-height:0.92; letter-spacing:0; color:{c_ink}; text-wrap:balance; }}
    .D {{ position:absolute; left:760px; top:1060px; width:236px; height:236px; background:{d_bg}; color:{d_ink}; display:flex; flex-direction:column; justify-content:space-between; padding:20px 22px; box-sizing:border-box; }}
    .D .n {{ font-family:'Barlow Condensed','Inter',sans-serif; font-weight:700; font-size:{70 if len(numeral) <= 4 else 54}px; line-height:0.95; text-transform:none; letter-spacing:-0.02em; }}
    .foot {{ position:absolute; left:56px; bottom:44px; width:560px; color:{c_ink}; }}
    """
    body = f"""
    <div class="A"></div>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="cred meta" data-role="meta">{esc(ctx.credit)}</div>
    <figure class="B">{_img(ctx, iw_, ih_, keep=True)}</figure>
    <div class="C"><div class="hl-zone"><h1 class="hl" {hl_attrs(4, 56)}>{esc(ctx.hl)}</h1></div>
      <div class="foot meta" data-role="meta" style="bottom:46px; position:absolute;">{esc(ctx.museum)}</div></div>
    <div class="D"><div class="mono" data-role="meta" style="color:{d_ink};">Plate</div><div class="n">{esc(numeral)}</div></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# 14. Fade to field: a diagonal dissolve of the painting into a saturated field that holds the headline
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 15. Masthead overlap: giant ARTFOLIO tucked behind a bleeding painting on a colour field
# ---------------------------------------------------------------------------


LAYOUTS: dict[str, Callable[[Any], tuple[str, str]]] = {
    "ad_tilt_bleed": ad_tilt_bleed,
    "ad_column_stack": ad_column_stack,
    "ad_block_stack": ad_block_stack,
}
