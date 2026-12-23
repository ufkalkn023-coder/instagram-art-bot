"""Phase 6 parametric editorial cover layouts for Artfolio Cover Lab.

Unlike the V1 layouts (one hand-placed pixel layout per composition), every layout here
derives its geometry from the artwork and the copy at render time:

* artwork boxes are fitted to the real aspect ratio (no blind cover crops) unless the
  composition is explicitly a crop study, and crops are anchored on the focal point;
* headline size follows its length and the space its zone really has, and every headline
  sits in a fixed-height zone so the shared Chromium auto-fit shrinks it instead of letting
  it overflow;
* colour fields sampled from the painting are corrected until their text passes APCA;
* the brand mark is one consistent signature (Inter 600, tracked caps) across the library.

Each engine returns ``(body_css, body_html)`` and is registered in ``EDITORIAL_LAYOUTS``.
"""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from typing import Any, Callable

from src.artwork_metadata import is_worded_date, states_bce
from src.cover_lab.design_system import (
    CompositionSpec,
    PaletteSpec,
    TypographyPairing,
    apca_contrast_lc,
    hex_to_rgb,
    rgb_to_hex,
)

W, H = 1080, 1350
_LIGHT_INK = "#FAF7F0"
_DARK_INK = "#111214"
_WEAK_LINE_END = {
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "but", "as", "with",
    "without", "by", "from", "into", "behind", "beyond", "under", "is",
}
_REGULAR_ONLY_FAMILIES = {
    "Newsreader", "EB Garamond", "Libre Baskerville", "Gloock", "DM Serif Display",
    "Gilda Display", "Young Serif", "Noto Serif Display", "Spectral", "Hanken Grotesk",
    "Schibsted Grotesk", "Instrument Sans", "Familjen Grotesk", "Unbounded", "Archivo",
    "IBM Plex Sans", "Anton", "Bebas Neue", "Archivo Black", "Instrument Serif", "Gloock",
}


# ---------------------------------------------------------------------------
# Context and shared helpers
# ---------------------------------------------------------------------------


@dataclass
class EditorialContext:
    brief: Any  # CreativeBrief (kept untyped to avoid an import cycle)
    comp: CompositionSpec
    palette: PaletteSpec
    typo: TypographyPairing
    profile: Any  # ArtworkVisualProfile
    assets: Any  # PreparedAssets
    font_scale: float = 1.0

    # --- copy -------------------------------------------------------------
    @property
    def hl(self) -> str:
        return str(self.brief.headline or "").strip()

    @property
    def credit(self) -> str:
        return str(self.brief.subline or self.brief.artist or "")

    @property
    def museum(self) -> str:
        return str(self.brief.museum or "Public Domain Archive")

    @property
    def kicker(self) -> str:
        return str(self.brief.kicker or "ARTFOLIO EDITION")

    @property
    def accession(self) -> str:
        return f"AF-{str(self.brief.artwork_id).upper()[:10]}"

    @property
    def year(self) -> str:
        date = str(self.brief.artwork_date or "")
        m = None if states_bce(date) else re.search(r"(1[0-9]{3}|20[0-2][0-9])", date)
        return m.group(1) if m else ""

    @property
    def art_title(self) -> str:
        return str(self.brief.artwork_title or "")

    # --- type -------------------------------------------------------------
    @property
    def disp(self) -> str:
        return f'"{self.typo.display_family}", "Inter", sans-serif'

    @property
    def acc(self) -> str:
        return f'"{self.typo.accent_family}", "Cormorant Garamond", serif'

    @property
    def meta(self) -> str:
        return f'"{self.typo.meta_family}", "Inter", sans-serif'

    @property
    def disp_weight(self) -> int:
        if self.typo.display_family in _REGULAR_ONLY_FAMILIES:
            return 400
        return int(self.typo.display_weight)

    @property
    def disp_case(self) -> str:
        return "uppercase" if self.typo.display_uppercase else "none"

    @property
    def disp_track(self) -> str:
        return f"{self.typo.display_tracking_em}em"

    @property
    def meta_weight(self) -> int:
        return 400 if self.typo.meta_family in _REGULAR_ONLY_FAMILIES else 500

    # --- artwork ----------------------------------------------------------
    @property
    def ar(self) -> float:
        try:
            return max(0.25, min(4.0, float(self.profile.aspect_ratio)))
        except (TypeError, ValueError):
            return 0.8

    @property
    def obj_pos(self) -> str:
        fx, fy = self.profile.focal_xy
        return f"{int(round(fx * 100))}% {int(round(fy * 100))}%"

    def param(self, key: str, default: Any) -> Any:
        return (self.comp.params or {}).get(key, default)


def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def fit_box(ar: float, max_w: float, max_h: float) -> tuple[int, int]:
    """Largest box with aspect ``ar`` (w/h) inside ``max_w`` x ``max_h``."""
    w = max_w
    h = w / ar
    if h > max_h:
        h = max_h
        w = h * ar
    return int(round(w)), int(round(h))


def area_box(ar: float, area: float, max_w: float, max_h: float) -> tuple[int, int]:
    """Box with aspect ``ar`` and roughly constant area, so tall and wide works weigh the same."""
    w = math.sqrt(area * ar)
    h = math.sqrt(area / ar)
    if w > max_w:
        w, h = max_w, max_w / ar
    if h > max_h:
        h, w = max_h, max_h * ar
    return int(round(w)), int(round(h))


def hl_size(text: str, base: int, min_px: int, scale: float = 1.0, ref_chars: int = 12) -> int:
    """Headline size that shrinks with length (square-root law keeps area roughly even)."""
    n = max(1, len(text.strip()))
    size = base if n <= ref_chars else base * math.sqrt(ref_chars / n)
    return int(max(min_px, min(base, size) * scale))


def balanced_lines(text: str, n: int) -> list[str]:
    """Split ``text`` into at most ``n`` lines with even length and no line ending on a weak word."""
    words = text.split()
    n = max(1, min(n, len(words)))
    if n == 1:
        return [text.strip()]
    best: tuple[float, list[str]] | None = None

    def rec(start: int, remaining: int, acc: list[str]) -> None:
        nonlocal best
        if remaining == 1:
            line = " ".join(words[start:])
            lines = acc + [line]
            lengths = [len(x) for x in lines]
            cost = float(max(lengths) - min(lengths))
            for ln in lines[:-1]:
                if ln.split()[-1].lower().strip(",:;") in _WEAK_LINE_END:
                    cost += 1000.0
            if best is None or cost < best[0]:
                best = (cost, lines)
            return
        for end in range(start + 1, len(words) - remaining + 2):
            rec(end, remaining - 1, acc + [" ".join(words[start:end])])

    rec(0, n, [])
    return best[1] if best else [text]


def word_groups(text: str, max_groups: int = 4) -> list[str]:
    """Group a headline into reading units: weak words attach to the following word."""
    words = text.split()
    groups: list[str] = []
    pending: list[str] = []
    for w in words:
        pending.append(w)
        if w.lower().strip(",:;") not in _WEAK_LINE_END:
            groups.append(" ".join(pending))
            pending = []
    if pending:
        if groups:
            groups[-1] = groups[-1] + " " + " ".join(pending)
        else:
            groups.append(" ".join(pending))
    while len(groups) > max_groups:
        # merge the shortest adjacent pair
        idx = min(range(len(groups) - 1), key=lambda i: len(groups[i]) + len(groups[i + 1]))
        groups[idx : idx + 2] = [groups[idx] + " " + groups[idx + 1]]
    return groups


def mix(a: str, b: str, t: float) -> str:
    ra, ga, ba = hex_to_rgb(a)
    rb, gb, bb = hex_to_rgb(b)
    return rgb_to_hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


def luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def saturation(hex_color: str) -> float:
    r, g, b = (c / 255.0 for c in hex_to_rgb(hex_color))
    mx, mn = max(r, g, b), min(r, g, b)
    return 0.0 if mx <= 0 else (mx - mn) / mx


def best_ink(bg: str, candidates: tuple[str, ...] = (_DARK_INK, _LIGHT_INK)) -> tuple[str, float]:
    scored = [(abs(apca_contrast_lc(c, bg)), c) for c in candidates]
    lc, ink = max(scored)
    return ink, lc


def readable_field(bg: str, min_lc: float = 64.0) -> tuple[str, str]:
    """Return ``(field, ink)`` where the field is nudged lighter/darker until ink passes APCA."""
    field = bg
    for _ in range(14):
        ink, lc = best_ink(field)
        if lc >= min_lc:
            return field, ink
        field = mix(field, "#000000", 0.12) if ink == _LIGHT_INK else mix(field, "#FFFFFF", 0.14)
    ink, _ = best_ink(field)
    return field, ink


def muted(ink: str, field: str) -> str:
    """Secondary text colour that keeps APCA >= 45 on ``field``."""
    for t in (0.32, 0.24, 0.16, 0.08, 0.0):
        cand = mix(ink, field, t)
        if abs(apca_contrast_lc(cand, field)) >= 45:
            return cand
    return ink


def sorted_swatches(ctx: EditorialContext) -> list[str]:
    sw = [s for s in (ctx.profile.pigment_swatches or ()) if isinstance(s, str) and s.startswith("#")]
    if len(sw) < 3:
        sw = list(sw) + ["#4B4237", "#7D6A54", "#A99375", "#2B2622", "#C9BCAA"]
    return sorted(dict.fromkeys(sw), key=luminance)


def hl_attrs(max_lines: int, min_px: int = 54) -> str:
    return f'data-role="headline" data-autofit="true" data-max-lines="{max_lines}" data-min-px="{min_px}"'


def detail_box(profile: Any, idx: int = 0) -> tuple[float, float, float, float]:
    """Normalised detail box exactly as the renderer crops it (shared so marks stay honest)."""
    boxes = list(profile.roi_boxes_norm or [])
    box = boxes[idx] if idx < len(boxes) else (0.3, 0.3, 0.7, 0.7)
    if profile.max_safe_zoom < 1.5:
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        half = 0.24
        box = (max(0.0, cx - half), max(0.0, cy - half), min(1.0, cx + half), min(1.0, cy + half))
    return tuple(float(v) for v in box)  # type: ignore[return-value]


def base_css(ctx: EditorialContext) -> str:
    """Shared rules: no synthetic bold/italic, one brand signature, image defaults."""
    return f"""
    .canvas, .canvas * {{ font-synthesis: none; }}
    .brand {{ position:absolute; font-family:"Inter", sans-serif; font-weight:600; font-size:18px; letter-spacing:0.30em; text-transform:uppercase; z-index:60; }}
    .meta {{ font-family:{ctx.meta}; font-weight:{ctx.meta_weight}; font-size:18px; line-height:1.4; }}
    .mono {{ font-family:"IBM Plex Mono", "Space Mono", monospace; font-size:17px; letter-spacing:0.08em; text-transform:uppercase; }}
    .art img, img.art {{ display:block; width:100%; height:100%; object-fit:cover; }}
    """


def _display_rule(ctx: EditorialContext, size: int, *, lh: float = 0.95, track: str | None = None,
                  case: str | None = None, color: str | None = None) -> str:
    # Bodoni Moda's automatic optical size picks hairlines that vanish at feed size (a "W"
    # reads as "V" plus a gap on dark grounds); pin a sturdier mid optical size.
    opsz = ' font-variation-settings:"opsz" 11;' if ctx.typo.display_family == "Bodoni Moda" else ""
    return opsz + (
        f"font-family:{ctx.disp}; font-weight:{ctx.disp_weight}; font-size:{size}px; "
        f"line-height:{lh}; letter-spacing:{track or ctx.disp_track}; "
        f"text-transform:{case or ctx.disp_case}; color:{color or ctx.palette.ink}; text-wrap:balance;"
    )


# ---------------------------------------------------------------------------
# FAMILY: Swiss Modular Grid
# ---------------------------------------------------------------------------

_SG_M, _SG_G = 64, 24
_SG_CW = (W - 2 * _SG_M - 5 * _SG_G) / 6.0


def _sg_x(col: int) -> int:
    return int(round(_SG_M + col * (_SG_CW + _SG_G)))


def _sg_span(a: int, b: int) -> int:
    return int(round((b - a + 1) * _SG_CW + (b - a) * _SG_G))


def _sg_guides(color: str) -> str:
    lines = "".join(
        f'<i class="sg-guide" style="left:{_sg_x(c)}px"></i><i class="sg-guide" style="left:{_sg_x(c) + int(_SG_CW)}px"></i>'
        for c in range(6)
    )
    return lines


def sg_hanging_columns(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    landscape = ctx.ar >= 1.15
    top = 150
    if landscape:
        ax, aw = _sg_x(0), _sg_span(0, 5)
        ah = int(min(aw / ctx.ar, 600))
    else:
        ax, aw = _sg_x(2), _sg_span(2, 5)
        ah = 760
    hl_top = top + ah + 48
    hl_h = H - 132 - hl_top
    size = hl_size(ctx.hl, 150 if landscape else 140, 64, ctx.font_scale, ref_chars=10)
    year_block = ""
    if not landscape and ctx.year:
        year_block = f'<div class="sg-year">{esc(ctx.year)}</div>'
    css = base_css(ctx) + f"""
    .sg-guide {{ position:absolute; top:0; bottom:0; width:1px; background:{p.ink}; opacity:0.07; z-index:1; }}
    .brand {{ top:64px; left:{_sg_x(0)}px; color:{p.ink}; }}
    .sg-kicker {{ position:absolute; top:66px; left:{_sg_x(2)}px; color:{p.muted_ink}; z-index:20; }}
    .sg-acc {{ position:absolute; top:66px; left:{_sg_x(4)}px; color:{p.muted_ink}; z-index:20; }}
    .art {{ position:absolute; left:{ax}px; top:{top}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:10; background:{p.surface}; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .sg-year {{ position:absolute; left:{_sg_x(0)}px; top:{top - 10}px; width:{_sg_span(0, 1)}px; font-family:{ctx.disp}; font-weight:{ctx.disp_weight}; font-size:92px; line-height:1; letter-spacing:-0.03em; color:{p.accent}; z-index:20; }}
    .sg-side {{ position:absolute; left:{_sg_x(0)}px; top:{top + ah - 120}px; width:{_sg_span(0, 1)}px; color:{p.muted_ink}; z-index:20; }}
    .hl-zone {{ position:absolute; left:{_sg_x(0)}px; top:{hl_top}px; width:{_sg_span(0, 5)}px; height:{hl_h}px; overflow:hidden; z-index:20; }}
    .hl {{ {_display_rule(ctx, size, lh=0.94, track='-0.02em')} }}
    .sg-rule {{ position:absolute; left:{_sg_x(0)}px; right:{_SG_M}px; bottom:104px; height:2px; background:{p.ink}; z-index:20; }}
    .sg-foot {{ position:absolute; left:{_sg_x(0)}px; right:{_SG_M}px; bottom:52px; display:flex; justify-content:space-between; color:{p.muted_ink}; z-index:20; }}
    """
    side = "" if landscape else f'<div class="sg-side meta" data-role="meta">{esc(ctx.art_title)[:80]}</div>'
    body = f"""
    {_sg_guides(p.ink)}
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="sg-kicker mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="sg-acc mono" data-role="meta">{esc(ctx.accession)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    {year_block}
    {side}
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="sg-rule"></div>
    <div class="sg-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def sg_bleed_module(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    art_left, art_h = 240, 880
    size = hl_size(ctx.hl, 118, 60, ctx.font_scale, ref_chars=14)
    lines = 2 if len(ctx.hl.split()) <= 5 else 3
    css = base_css(ctx) + f"""
    .art {{ position:absolute; left:{art_left}px; top:0; right:0; height:{art_h}px; overflow:hidden; z-index:10; background:{p.surface}; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .sg-strip {{ position:absolute; left:{_SG_M}px; top:64px; width:{art_left - _SG_M - 32}px; height:{art_h - 64}px; z-index:20; }}
    .brand {{ position:absolute; left:0; top:0; color:{p.ink}; writing-mode:vertical-rl; transform:rotate(180deg); }}
    .sg-kick {{ position:absolute; left:0; bottom:0; color:{p.muted_ink}; writing-mode:vertical-rl; transform:rotate(180deg); }}
    .sg-mod {{ position:absolute; left:{art_left}px; top:{art_h}px; width:72px; height:72px; background:{p.accent}; z-index:15; }}
    .sg-bar {{ position:absolute; left:{_SG_M}px; right:{_SG_M}px; top:{art_h + 40}px; height:10px; background:{p.ink}; z-index:20; }}
    .hl-zone {{ position:absolute; left:{_SG_M}px; right:{_SG_M}px; top:{art_h + 78}px; height:{H - art_h - 78 - 112}px; overflow:hidden; z-index:20; }}
    .hl {{ {_display_rule(ctx, size, lh=0.92, track='-0.025em')} }}
    .sg-foot {{ position:absolute; left:{_SG_M}px; right:{_SG_M}px; bottom:52px; display:flex; justify-content:space-between; color:{p.muted_ink}; z-index:20; }}
    """
    body = f"""
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="sg-strip">
      <div class="brand" data-role="brand">ARTFOLIO</div>
      <div class="sg-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    </div>
    <div class="sg-mod"></div>
    <div class="sg-bar"></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(lines, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="sg-foot meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def sg_vertical_axis(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    aw, ah = fit_box(ctx.ar, 720, 1000)
    ax, ay = _SG_M, 150
    zone_left = ax + aw + 44
    zone_w = W - _SG_M - zone_left
    size = hl_size(ctx.hl, 128, 58, ctx.font_scale, ref_chars=16)
    css = base_css(ctx) + f"""
    .brand {{ top:64px; left:{_SG_M}px; color:{p.ink}; }}
    .sg-kicker {{ position:absolute; top:66px; right:{_SG_M}px; color:{p.muted_ink}; }}
    .art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; z-index:10; background:{p.surface}; }}
    .hl-zone {{ position:absolute; left:{zone_left}px; top:{ay}px; width:{zone_w}px; height:{H - ay - 64}px; overflow:hidden; z-index:20; display:flex; justify-content:flex-start; }}
    .hl {{ {_display_rule(ctx, size, lh=0.9, track='-0.01em')} writing-mode:vertical-rl; transform:rotate(180deg); max-height:{H - ay - 64}px; }}
    .cap {{ position:absolute; left:{ax}px; top:{ay + ah + 32}px; width:{aw}px; border-top:2px solid {p.ink}; padding-top:16px; display:grid; grid-template-columns:1fr 1fr; gap:24px; color:{p.muted_ink}; z-index:20; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="sg-kicker mono" data-role="meta">{esc(ctx.kicker)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(2, 58)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# FAMILY: Quiet Luxury (negative space)
# ---------------------------------------------------------------------------



def ql_horizon_low(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    sw = W - 128
    # Natural height up to 600px: a fixed short strip cut the heads off moderately wide works.
    sh = int(max(260, min(sw / ctx.ar, 600)))
    strip_top = H - 200 - sh
    size = hl_size(ctx.hl, 120, 66, ctx.font_scale, ref_chars=16)
    css = base_css(ctx) + f"""
    .brand {{ top:96px; left:50%; transform:translateX(-50%); color:{p.ink}; }}
    .hl-zone {{ position:absolute; left:120px; right:120px; top:200px; height:{strip_top - 260}px; overflow:hidden; display:flex; align-items:center; justify-content:center; text-align:center; }}
    .hl {{ {_display_rule(ctx, size, lh=1.02, track='-0.01em', case='none')} }}
    .art {{ position:absolute; left:64px; width:{sw}px; top:{strip_top}px; height:{sh}px; overflow:hidden; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .cap {{ position:absolute; left:64px; right:64px; top:{strip_top + sh + 28}px; display:flex; justify-content:space-between; color:{p.muted_ink}; font-size:17px; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 56)}>{esc(ctx.hl)}</h1></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# FAMILY: Museum Catalogue
# ---------------------------------------------------------------------------


def mc_gallery_wall(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    pw, ph = fit_box(ctx.ar, 520, 600)
    frame = 14
    cx, cy = 400, 690
    left, top = cx - pw // 2 - frame, cy - ph // 2 - frame
    fw, fh = pw + 2 * frame, ph + 2 * frame
    card_left = left + fw + 44
    lit = mix(p.ground, "#FFFFFF", 0.28)
    shade = mix(p.ground, "#000000", 0.08)
    floor = mix(p.ground, "#000000", 0.12)
    frame_col = "#1C1916" if luminance(p.ground) > 0.45 else mix(p.ground, "#FFFFFF", 0.7)
    size = hl_size(ctx.hl, 116, 66, ctx.font_scale, ref_chars=14)
    css = base_css(ctx) + f"""
    .wall {{ position:absolute; inset:0 0 88px 0; background:radial-gradient(ellipse 70% 55% at 38% 50%, {lit} 0%, {p.ground} 55%, {shade} 100%); }}
    .floor {{ position:absolute; left:0; right:0; bottom:0; height:88px; background:{floor}; border-top:1px solid {mix(floor, '#000000', 0.15)}; }}
    .mc-kick {{ position:absolute; left:88px; top:96px; color:{p.muted_ink}; }}
    .hl-zone {{ position:absolute; left:88px; right:88px; top:132px; height:{max(150, top - 132 - 48)}px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em')} }}
    .frame {{ position:absolute; left:{left}px; top:{top}px; width:{fw}px; height:{fh}px; background:{frame_col}; padding:{frame}px; box-shadow:0 22px 44px rgba(0,0,0,0.28), 0 4px 10px rgba(0,0,0,0.18); }}
    .frame .art {{ width:100%; height:100%; overflow:hidden; box-shadow:inset 0 0 0 2px rgba(255,255,255,0.18); }}
    .label {{ position:absolute; left:{card_left}px; top:{top + fh - 196}px; width:{min(250, W - 48 - card_left)}px; height:196px; overflow:hidden; background:#FBFAF6; padding:16px 18px; box-shadow:0 2px 6px rgba(0,0,0,0.14); color:#1B1A18; }}
    .label .l-artist {{ font-family:"Inter", sans-serif; font-weight:600; font-size:17px; line-height:1.3; }}
    .label .l-title {{ font-family:{ctx.acc}; font-style:italic; font-size:19px; line-height:1.2; margin-top:6px; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }}
    .label .l-museum {{ font-family:"Inter", sans-serif; font-size:17px; line-height:1.3; color:#4A4743; margin-top:8px; }}
    .brand {{ right:56px; bottom:32px; color:{best_ink(floor)[0]}; }}
    """
    body = f"""
    <div class="wall"></div><div class="floor"></div>
    <div class="mc-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(2, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="frame"><figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure></div>
    <div class="label"><div class="l-artist" data-role="meta">{esc(ctx.credit)}</div><div class="l-title">{esc(ctx.art_title)}</div><div class="l-museum" data-role="meta">{esc(ctx.museum)}</div></div>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    """
    return css, body


def mc_opening_spread(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    page = mix(p.ground, "#FFFFFF", 0.35)
    pw, ph = fit_box(ctx.ar, 470, 1000)
    px = 540 + (540 - pw) // 2 + 6
    py = 130 + (1000 - ph) // 2
    size = hl_size(ctx.hl, 100, 58, ctx.font_scale, ref_chars=12)
    css = base_css(ctx) + f"""
    .lp {{ position:absolute; left:0; top:0; width:540px; height:{H}px; background:{p.ground}; }}
    .rp {{ position:absolute; left:540px; top:0; width:540px; height:{H}px; background:{page}; }}
    .gut-l {{ position:absolute; left:500px; top:0; width:40px; height:{H}px; background:linear-gradient(90deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.10) 100%); z-index:5; }}
    .gut-r {{ position:absolute; left:540px; top:0; width:56px; height:{H}px; background:linear-gradient(90deg, rgba(0,0,0,0.13) 0%, rgba(0,0,0,0) 100%); z-index:5; }}
    .run {{ position:absolute; left:72px; top:72px; color:{p.muted_ink}; }}
    .hl-zone {{ position:absolute; left:72px; width:400px; top:300px; height:620px; overflow:hidden; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=1.0, track='-0.01em', case='none')} }}
    .rule {{ position:absolute; left:72px; top:960px; width:48px; height:2px; background:{p.accent}; }}
    .cred {{ position:absolute; left:72px; width:400px; top:990px; color:{p.muted_ink}; }}
    .brand {{ left:72px; bottom:64px; color:{p.ink}; }}
    .art {{ position:absolute; left:{px}px; top:{py}px; width:{pw}px; height:{ph}px; overflow:hidden; z-index:8; box-shadow:0 1px 2px rgba(0,0,0,0.18); }}
    .plate-cap {{ position:absolute; left:{px}px; top:{py + ph + 18}px; width:{pw}px; font-family:{ctx.acc}; font-style:italic; font-size:18px; color:{muted(p.ink, page)}; z-index:8; }}
    """
    body = f"""
    <div class="lp"></div><div class="rp"></div><div class="gut-l"></div><div class="gut-r"></div>
    <div class="run mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(5, 54)}>{esc(ctx.hl)}</h1></div>
    <div class="rule"></div>
    <div class="cred meta" data-role="meta">{esc(ctx.credit)}<br/>{esc(ctx.museum)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="plate-cap" data-role="meta">Pl. I &nbsp; {esc(ctx.art_title)[:70]}</div>
    <div class="brand" data-role="brand">ARTFOLIO</div>
    """
    return css, body


def mc_plate_label(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    pw, ph = fit_box(ctx.ar, 872, 780)
    px, py = (W - pw) // 2, 112
    label_top = py + ph + 48
    size = hl_size(ctx.hl, 80, 60, ctx.font_scale, ref_chars=16)
    rows = [("Artist", ctx.brief.artist or ctx.credit), ("Date", ctx.brief.artwork_date or "Undated"), ("Collection", ctx.museum)]
    rows_html = "".join(
        f'<div class="row"><span class="k mono">{esc(k)}</span><span class="v meta" data-role="meta">{esc(v)}</span></div>' for k, v in rows
    )
    css = base_css(ctx) + f"""
    .brand {{ top:48px; left:104px; color:{p.ink}; }}
    .acc {{ position:absolute; top:50px; right:104px; color:{p.muted_ink}; }}
    .art {{ position:absolute; left:{px}px; top:{py}px; width:{pw}px; height:{ph}px; overflow:hidden; box-shadow:0 10px 30px rgba(0,0,0,0.16); }}
    .lab {{ position:absolute; left:104px; right:104px; top:{label_top}px; bottom:64px; border-top:2px solid {p.ink}; padding-top:22px; display:grid; grid-template-columns:1.25fr 1fr; gap:40px; }}
    .hl-zone {{ height:{H - 64 - label_top - 24}px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=1.0, track='-0.01em', case='none')} }}
    .row {{ display:grid; grid-template-columns:120px 1fr; gap:12px; padding:8px 0; border-bottom:1px solid {mix(p.ink, p.ground, 0.75)}; }}
    .row .k {{ color:{p.muted_ink}; }}
    .row .v {{ color:{p.ink}; font-size:18px; line-height:1.3; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="acc mono" data-role="meta">{esc(ctx.accession)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <section class="lab">
      <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 54)}>{esc(ctx.hl)}</h1></div>
      <div class="rows">{rows_html}</div>
    </section>
    """
    return css, body


# ---------------------------------------------------------------------------
# FAMILY: Color Field (fields sampled from the painting itself)
# ---------------------------------------------------------------------------


def _most_saturated(sw: list[str]) -> str:
    return max(sw, key=lambda s: (saturation(s) * (0.35 + luminance(s))))


def cf_two_fields(ctx: EditorialContext) -> tuple[str, str]:
    sw = sorted_swatches(ctx)
    top_field, top_ink = readable_field(mix(sw[0], "#000000", 0.25), 70)
    bottom_field, bottom_ink = readable_field(_most_saturated(sw[1:]), 60)
    seam = 820
    aw, ah = fit_box(ctx.ar, 540, 600)
    art_top = seam - ah // 2
    size = hl_size(ctx.hl, 116, 64, ctx.font_scale, ref_chars=14)
    css = base_css(ctx) + f"""
    .canvas {{ background:linear-gradient(180deg, {top_field} 0px, {top_field} {seam - 30}px, {bottom_field} {seam + 30}px, {bottom_field} {H}px) !important; }}
    .brand {{ top:72px; left:88px; color:{top_ink}; }}
    .cf-kick {{ position:absolute; top:74px; right:88px; color:{muted(top_ink, top_field)}; }}
    .hl-zone {{ position:absolute; left:88px; right:88px; top:150px; height:{art_top - 150 - 44}px; overflow:hidden; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.015em', color=top_ink)} }}
    .art {{ position:absolute; left:{(W - aw) // 2}px; top:{art_top}px; width:{aw}px; height:{ah}px; overflow:hidden; box-shadow:0 30px 60px rgba(0,0,0,0.32); z-index:10; }}
    .cap {{ position:absolute; left:88px; right:88px; bottom:56px; display:flex; justify-content:space-between; color:{bottom_ink}; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="cf-kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 56)}>{esc(ctx.hl)}</h1></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body



def cf_pigment_bands(ctx: EditorialContext) -> tuple[str, str]:
    sw = list(reversed(sorted_swatches(ctx)))[:5]  # light -> dark
    while len(sw) < 5:
        sw.append(mix(sw[-1], "#000000", 0.25))
    band_h = H // 5
    first, ink0 = readable_field(sw[0], 66)
    sw[0] = first
    last, ink4 = readable_field(sw[4], 60)
    sw[4] = last
    aw, ah = fit_box(ctx.ar, 600, 760)
    art_top = int(H / 2 - ah / 2) + 20
    size = hl_size(ctx.hl, 100, 60, ctx.font_scale, ref_chars=16)
    bands = "".join(
        f'<div class="band" style="top:{i * band_h}px;background:{c}"></div>' for i, c in enumerate(sw)
    )
    labels = "".join(
        f'<div class="hex mono" style="top:{i * band_h + band_h - 44}px;color:{best_ink(c)[0]}">{c}</div>'
        for i, c in enumerate(sw[1:4], start=1)
    )
    css = base_css(ctx) + f"""
    .band {{ position:absolute; left:0; right:0; height:{band_h}px; }}
    .hex {{ position:absolute; left:88px; z-index:12; }}
    .brand {{ top:44px; right:88px; color:{ink0}; }}
    .hl-zone {{ position:absolute; left:88px; right:88px; top:72px; height:{band_h - 88}px; overflow:hidden; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.01em', color=ink0)} }}
    .art {{ position:absolute; right:88px; top:{max(band_h + 24, art_top)}px; width:{aw}px; height:{ah}px; overflow:hidden; box-shadow:0 24px 50px rgba(0,0,0,0.30); z-index:10; }}
    .cap {{ position:absolute; left:88px; bottom:52px; width:{W - 176 - aw - 40}px; color:{ink4}; z-index:12; }}
    """
    body = f"""
    {bands}{labels}
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(2, 54)}>{esc(ctx.hl)}</h1></div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="cap meta" data-role="meta">{esc(ctx.credit)}<br/>{esc(ctx.museum)}</div>
    """
    return css, body


def cf_soft_glow(ctx: EditorialContext) -> tuple[str, str]:
    sw = sorted_swatches(ctx)
    edge, ink = readable_field(mix(sw[0], "#000000", 0.35), 72)
    glow = mix(_most_saturated(sw), "#FFFFFF", 0.08)
    aw, ah = fit_box(ctx.ar, 620, 700)
    top = 150 + (700 - ah) // 2
    size = hl_size(ctx.hl, 104, 62, ctx.font_scale, ref_chars=16)
    css = base_css(ctx) + f"""
    .canvas {{ background:radial-gradient(ellipse 62% 46% at 50% {int((top + ah / 2) / H * 100)}%, {glow} 0%, {mix(glow, edge, 0.55)} 45%, {edge} 85%) !important; }}
    .brand {{ top:72px; left:50%; transform:translateX(-50%); color:{ink}; }}
    .art {{ position:absolute; left:{(W - aw) // 2}px; top:{top}px; width:{aw}px; height:{ah}px; overflow:hidden; box-shadow:0 40px 90px rgba(0,0,0,0.45); }}
    .hl-zone {{ position:absolute; left:96px; right:96px; top:{max(top + ah + 56, 900)}px; bottom:150px; overflow:hidden; display:flex; align-items:flex-start; justify-content:center; text-align:center; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em', color=ink)} }}
    .cap {{ position:absolute; left:96px; right:96px; bottom:60px; text-align:center; color:{muted(ink, edge)}; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(2, 56)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta">{esc(ctx.credit)} · {esc(ctx.museum)}</div>
    """
    return css, body



# ---------------------------------------------------------------------------
# Editorial Brutalism (joins the Bold Statement family)
# ---------------------------------------------------------------------------


def bs_table_cover(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    m, b = 40, 3
    hdr, art_h, hl_h, data_h = 80, 700, 300, 150
    cell_bg = p.accent
    on_acc, lc = best_ink(cell_bg, (p.ink, p.knockout_ink, _DARK_INK, _LIGHT_INK))
    if lc < 62:
        cell_bg, on_acc = p.ground, p.ink
    size = hl_size(ctx.hl, 112, 58, ctx.font_scale, ref_chars=14)
    cells = [("Artist", ctx.brief.artist or ctx.credit), ("Date", ctx.brief.artwork_date or "Undated"), ("Collection", ctx.museum)]
    data_html = "".join(
        f'<div class="dc"><div class="k mono">{esc(k)}</div><div class="v" data-role="meta">{esc(v)}</div></div>' for k, v in cells
    )
    css = base_css(ctx) + f"""
    .tbl {{ position:absolute; left:{m}px; right:{m}px; top:{m}px; border:{b}px solid {p.ink}; display:grid; grid-template-rows:{hdr}px {art_h}px {hl_h}px {data_h}px; }}
    .tbl > * {{ border-bottom:{b}px solid {p.ink}; min-height:0; }}
    .tbl > *:last-child {{ border-bottom:none; }}
    .hdr {{ display:grid; grid-template-columns:1fr 1fr 1fr; }}
    .hdr > div {{ display:flex; align-items:center; padding:0 20px; border-right:{b}px solid {p.ink}; color:{p.ink}; }}
    .hdr > div:last-child {{ border-right:none; justify-content:flex-end; }}
    .brand {{ position:static; color:{p.ink}; }}
    .art {{ overflow:hidden; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .hlc {{ background:{cell_bg}; padding:26px 28px; overflow:hidden; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=0.9, track='-0.02em', case='uppercase', color=on_acc)} }}
    .data {{ display:grid; grid-template-columns:1fr 1fr 1fr; }}
    .dc {{ padding:16px 20px; border-right:{b}px solid {p.ink}; overflow:hidden; }}
    .dc:last-child {{ border-right:none; }}
    .dc .k {{ color:{p.muted_ink}; }}
    .dc .v {{ font-family:{ctx.meta}; font-weight:{ctx.meta_weight}; font-size:20px; line-height:1.25; color:{p.ink}; margin-top:8px; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }}
    """
    body = f"""
    <section class="tbl">
      <div class="hdr"><div><span class="brand" data-role="brand">ARTFOLIO</span></div><div class="mono" data-role="meta">{esc(ctx.kicker)}</div><div class="mono" data-role="meta">{esc(ctx.accession)}</div></div>
      <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
      <div class="hlc"><h1 class="hl" {hl_attrs(2, 58)}>{esc(ctx.hl)}</h1></div>
      <div class="data">{data_html}</div>
    </section>
    """
    return css, body


def bs_spec_sheet(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    m = 48
    art_w, art_h = 560, 800
    size = hl_size(ctx.hl, 128, 64, ctx.font_scale, ref_chars=20)
    rows = [
        ("Object", ctx.art_title or "Untitled"),
        ("Artist", ctx.brief.artist or ctx.credit),
        ("Date", ctx.brief.artwork_date or "Undated"),
        ("Collection", ctx.museum),
        ("File", ctx.accession),
    ]
    rows_html = "".join(
        f'<div class="r"><div class="k mono">{esc(k)}</div><div class="v" data-role="meta">{esc(v)}</div></div>' for k, v in rows
    )
    css = base_css(ctx) + f"""
    .art {{ position:absolute; left:{m}px; top:{m}px; width:{art_w}px; height:{art_h}px; overflow:hidden; outline:3px solid {p.ink}; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .spec {{ position:absolute; left:{m + art_w + 32}px; right:{m}px; top:{m}px; height:{art_h}px; border-top:3px solid {p.ink}; overflow:hidden; }}
    .brand {{ position:static; display:block; color:{p.ink}; padding:16px 0 18px; border-bottom:3px solid {p.ink}; }}
    .r {{ padding:12px 0; border-bottom:1px solid {p.ink}; }}
    .r .k {{ color:{p.muted_ink}; }}
    .r .v {{ font-family:{ctx.meta}; font-weight:{ctx.meta_weight}; font-size:20px; line-height:1.25; color:{p.ink}; margin-top:4px; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }}
    .bar {{ position:absolute; left:{m}px; right:{m}px; top:{m + art_h + 36}px; height:8px; background:{p.accent}; }}
    .hl-zone {{ position:absolute; left:{m}px; right:{m}px; top:{m + art_h + 68}px; bottom:{m}px; overflow:hidden; display:flex; align-items:flex-end; }}
    .hl {{ {_display_rule(ctx, size, lh=0.96, track='-0.01em', case='uppercase')} }}
    """
    body = f"""
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <section class="spec"><span class="brand" data-role="brand">ARTFOLIO</span>{rows_html}</section>
    <div class="bar"></div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 58)}>{esc(ctx.hl)}</h1></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# FAMILY: Archival Collage
# ---------------------------------------------------------------------------


def ac_taped_print(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    aw, ah = fit_box(ctx.ar, 660, 780)
    border = 20
    pw, ph = aw + 2 * border, ah + 2 * border
    strip_h_est = 210
    total = ph - 60 + strip_h_est + 90
    top = max(120, (H - total) // 2 + 10)
    left = (W - pw) // 2 - 20
    size = hl_size(ctx.hl, 92, 58, ctx.font_scale, ref_chars=16)
    tape = "rgba(232,222,196,0.82)"
    css = base_css(ctx) + f"""
    .brand {{ top:64px; left:88px; color:{p.ink}; }}
    .print {{ position:absolute; left:{left}px; top:{top}px; width:{pw}px; height:{ph}px; background:#FBFAF6; padding:{border}px; transform:rotate(-2deg); box-shadow:0 16px 34px rgba(0,0,0,0.24), 0 2px 4px rgba(0,0,0,0.12); z-index:10; }}
    .print .art {{ width:100%; height:100%; overflow:hidden; }}
    .tape {{ position:absolute; width:156px; height:44px; background:{tape}; box-shadow:0 1px 3px rgba(0,0,0,0.12); z-index:14; }}
    .t1 {{ left:{left - 50}px; top:{top + 4}px; transform:rotate(-38deg); }}
    .t2 {{ left:{left + pw - 104}px; top:{top - 10}px; transform:rotate(34deg); }}
    .stamp {{ position:absolute; right:84px; top:52px; width:150px; height:150px; border:3px solid {p.accent}; border-radius:50%; transform:rotate(-12deg); display:flex; flex-direction:column; align-items:center; justify-content:center; color:{p.accent}; z-index:20; text-align:center; }}
    .strip {{ position:absolute; left:110px; right:110px; top:{top + ph - 60}px; background:#FBFAF6; padding:22px 30px 24px; transform:rotate(1.2deg); box-shadow:0 6px 16px rgba(0,0,0,0.20); z-index:18; max-height:{strip_h_est + 40}px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=1.0, track='-0.01em', color='#141312')} }}
    .typed {{ position:absolute; left:136px; right:110px; top:{top + ph - 60 + strip_h_est + 60}px; font-family:"IBM Plex Mono", monospace; font-size:17px; line-height:1.5; color:{p.ink}; z-index:18; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="stamp mono" data-role="meta"><span>FILE</span><span>{esc(ctx.accession[3:9])}</span></div>
    <div class="print"><figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure></div>
    <div class="tape t1"></div><div class="tape t2"></div>
    <div class="strip"><h1 class="hl" {hl_attrs(3, 54)}>{esc(ctx.hl)}</h1></div>
    <div class="typed" data-role="meta">{esc(ctx.credit)}. {esc(ctx.museum)}.</div>
    """
    return css, body


def ac_loupe_evidence(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    ww, wh = fit_box(ctx.ar, 560, 700)
    wx, wy = 72, 170
    d = 360
    lx, ly = W - 72 - d, 210 if wh >= 520 else wy
    roi = (ctx.assets.roi_uris or [ctx.assets.main_uri])[0]
    x0, y0, x1, y1 = detail_box(ctx.profile, 0)
    bw, bh = (x1 - x0) * ww, (y1 - y0) * wh
    r = max(14.0, min(bw, bh) / 2.0)
    mcx, mcy = wx + (x0 + x1) / 2.0 * ww, wy + (y0 + y1) / 2.0 * wh
    zoom = d / max(1.0, 2 * r)
    lcx, lcy = lx + d / 2, ly + d / 2
    ang = math.atan2(lcy - mcy, lcx - mcx)
    sx, sy = mcx + r * math.cos(ang), mcy + r * math.sin(ang)
    ex, ey = lcx - (d / 2) * math.cos(ang), lcy - (d / 2) * math.sin(ang)
    hl_top = max(wy + wh, ly + d) + 64
    size = hl_size(ctx.hl, 104, 58, ctx.font_scale, ref_chars=16)
    css = base_css(ctx) + f"""
    .brand {{ top:72px; left:72px; color:{p.ink}; }}
    .kick {{ position:absolute; top:74px; right:72px; color:{p.muted_ink}; }}
    .whole {{ position:absolute; left:{wx}px; top:{wy}px; width:{ww}px; height:{wh}px; overflow:hidden; box-shadow:0 8px 24px rgba(0,0,0,0.16); }}
    .loupe {{ position:absolute; left:{lx}px; top:{ly}px; width:{d}px; height:{d}px; border-radius:50%; overflow:hidden; border:4px solid {p.ink}; box-shadow:0 14px 34px rgba(0,0,0,0.25); z-index:12; }}
    .loupe img {{ width:100%; height:100%; object-fit:cover; display:block; }}
    .lens-cap {{ position:absolute; left:{lx}px; width:{d}px; top:{ly + d + 14}px; text-align:center; color:{p.muted_ink}; z-index:12; }}
    svg.ev {{ position:absolute; left:0; top:0; z-index:11; pointer-events:none; }}
    .hl-zone {{ position:absolute; left:72px; right:72px; top:{hl_top}px; bottom:150px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em')} }}
    .cap {{ position:absolute; left:72px; right:72px; bottom:60px; border-top:1px solid {p.ink}; padding-top:14px; display:flex; justify-content:space-between; color:{p.muted_ink}; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="kick mono" data-role="meta">{esc(ctx.kicker)}</div>
    <figure class="whole"><img class="art" src="{ctx.assets.main_uri}" alt="" /></figure>
    <svg class="ev" width="{W}" height="{H}" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg">
      <circle cx="{mcx:.1f}" cy="{mcy:.1f}" r="{r:.1f}" fill="none" stroke="{p.accent}" stroke-width="3" />
      <line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" stroke="{p.accent}" stroke-width="2" />
    </svg>
    <div class="loupe"><img src="{roi}" alt="" /></div>
    <div class="lens-cap mono" data-role="meta">DETAIL ×{zoom:.1f}</div>
    <div class="hl-zone"><h1 class="hl" {hl_attrs(3, 54)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


def ac_label_strips(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    n_words = len(ctx.hl.split())
    groups = balanced_lines(ctx.hl, 2 if n_words <= 4 else (3 if n_words <= 6 else 4))
    border = 12
    iw, ih = fit_box(ctx.ar, 800 - 2 * border, 860 - 2 * border)
    aw, ah = iw + 2 * border, ih + 2 * border  # the border sits outside the work, not on it
    pitch = 100
    strips_h = (len(groups) - 1) * pitch + 110
    overlap = min(150, ah // 5)
    total = ah - overlap + strips_h + 110
    top = max(110, (H - total) // 2)
    first_strip = top + ah - overlap
    size = hl_size(max(groups, key=len), 74, 54, ctx.font_scale, ref_chars=12)
    strips = "".join(
        f'<div class="strip" style="top:{first_strip + i * pitch}px;left:{80 + (i % 2) * 90}px;transform:rotate({(-1.1 if i % 2 == 0 else 0.8)}deg)">'
        f'<h1 class="hl" {hl_attrs(1, 54)}>{esc(g)}</h1></div>'
        for i, g in enumerate(groups)
    )
    css = base_css(ctx) + f"""
    .brand {{ top:56px; right:80px; color:{p.ink}; }}
    .art {{ position:absolute; left:{(W - aw) // 2}px; top:{top}px; width:{aw}px; height:{ah}px; overflow:hidden; border:{border}px solid #FBFAF6; box-shadow:0 14px 32px rgba(0,0,0,0.22); }}
    .strip {{ position:absolute; max-width:{W - 200}px; background:#FBFAF6; padding:12px 26px 14px; box-shadow:0 4px 12px rgba(0,0,0,0.22); z-index:20; white-space:nowrap; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=1.0, track='-0.01em', color='#141312')} white-space:nowrap; }}
    .cap {{ position:absolute; left:110px; right:110px; top:{first_strip + strips_h + 26}px; color:{p.ink}; font-family:"IBM Plex Mono", monospace; font-size:17px; z-index:20; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    {strips}
    <div class="cap" data-role="meta">{esc(ctx.credit)} / {esc(ctx.museum)}</div>
    """
    return css, body


def ac_mounted_proof(ctx: EditorialContext) -> tuple[str, str]:
    p = ctx.palette
    aw, ah = fit_box(ctx.ar, 740, 820)
    ax, ay = (W - aw) // 2, 170
    off, ln = 18, 44
    marks = []
    for cx, cy, dx, dy in ((ax, ay, -1, -1), (ax + aw, ay, 1, -1), (ax, ay + ah, -1, 1), (ax + aw, ay + ah, 1, 1)):
        marks.append(f'<line x1="{cx + dx * off}" y1="{cy}" x2="{cx + dx * (off + ln)}" y2="{cy}" />')
        marks.append(f'<line x1="{cx}" y1="{cy + dy * off}" x2="{cx}" y2="{cy + dy * (off + ln)}" />')
    reg = ""
    for rx in (ax - 52, ax + aw + 52):
        ry = ay + ah // 2
        reg += (
            f'<circle cx="{rx}" cy="{ry}" r="13" fill="none" />'
            f'<line x1="{rx - 22}" y1="{ry}" x2="{rx + 22}" y2="{ry}" /><line x1="{rx}" y1="{ry - 22}" x2="{rx}" y2="{ry + 22}" />'
        )
    chips = "".join(f'<i style="background:{c}"></i>' for c in (sorted_swatches(ctx)[:5] + [p.accent]))
    bar_top = ay + ah + 36
    # A century or BCE date is in the credit; it has no single year to print and is not undated either.
    year = ctx.year or ("" if is_worded_date(ctx.brief.artwork_date) or states_bce(ctx.brief.artwork_date) else "UNDATED")
    proof = f'<div class="proof mono" data-role="meta">{esc(year)}</div>' if year else ""
    size = hl_size(ctx.hl, 96, 62, ctx.font_scale, ref_chars=16)
    css = base_css(ctx) + f"""
    .brand {{ top:64px; left:72px; color:{p.ink}; }}
    .acc {{ position:absolute; top:66px; right:72px; color:{p.muted_ink}; }}
    .art {{ position:absolute; left:{ax}px; top:{ay}px; width:{aw}px; height:{ah}px; overflow:hidden; }}
    svg.marks {{ position:absolute; left:0; top:0; z-index:12; }}
    svg.marks line, svg.marks circle {{ stroke:{p.ink}; stroke-width:1.5; }}
    .chips {{ position:absolute; left:{ax}px; top:{bar_top}px; display:flex; gap:2px; }}
    .chips i {{ display:block; width:38px; height:22px; }}
    .proof {{ position:absolute; right:{W - ax - aw}px; top:{bar_top}px; color:{p.muted_ink}; }}
    .hl-zone {{ position:absolute; left:{min(ax, 120)}px; right:{min(W - ax - aw, 120)}px; top:{bar_top + 58}px; bottom:116px; overflow:hidden; }}
    .hl {{ {_display_rule(ctx, size, lh=0.98, track='-0.01em')} }}
    .cap {{ position:absolute; left:{min(ax, 120)}px; right:{min(W - ax - aw, 120)}px; bottom:56px; display:flex; justify-content:space-between; color:{p.muted_ink}; }}
    """
    body = f"""
    <div class="brand" data-role="brand">ARTFOLIO</div>
    <div class="acc mono" data-role="meta">PROOF · {esc(ctx.accession)}</div>
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <svg class="marks" width="{W}" height="{H}" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" fill="none">{''.join(marks)}{reg}</svg>
    <div class="chips">{chips}</div>
    {proof}
    <div class="hl-zone"><h1 class="hl" {hl_attrs(2, 54)}>{esc(ctx.hl)}</h1></div>
    <div class="cap meta" data-role="meta"><span>{esc(ctx.credit)}</span><span>{esc(ctx.museum)}</span></div>
    """
    return css, body


# ---------------------------------------------------------------------------
# Layered Typography evolutions
# ---------------------------------------------------------------------------


def lt_word_mosaic(ctx: EditorialContext) -> tuple[str, str]:
    """Words replace cells of a 3x4 grid laid over the painting; the subject's cell stays image."""
    p = ctx.palette
    cols, rows = 3, 4
    cw, ch = W / cols, H / rows
    fx, fy = ctx.profile.focal_xy
    focal = (min(rows - 1, int(fy * rows)), min(cols - 1, int(fx * cols)))
    blocked = {focal}
    # Keep the subject readable: also block the cell under the focal point vertically
    # when the focus sits near a cell border.
    if (fy * rows) % 1 > 0.7 and focal[0] + 1 < rows:
        blocked.add((focal[0] + 1, focal[1]))
    elif (fy * rows) % 1 < 0.3 and focal[0] - 1 >= 0:
        blocked.add((focal[0] - 1, focal[1]))
    meta_cell = (rows - 1, 0) if (rows - 1, 0) not in blocked else (rows - 1, cols - 1)
    blocked.add(meta_cell)
    avail = [(r, c) for r in range(rows) for c in range(cols) if (r, c) not in blocked]
    groups = word_groups(ctx.hl, 4)
    n = len(groups)
    if n == 1:
        picks = [avail[0]]
    else:
        picks = [avail[round(k * (len(avail) - 1) / (n - 1))] for k in range(n)]
    cells_html = []
    used: set[tuple[int, int]] = set(picks)
    for g, (r, c) in zip(groups, picks):
        span = 1
        if len(g) > 8 and c + 1 < cols and (r, c + 1) not in blocked and (r, c + 1) not in used:
            span = 2
            used.add((r, c + 1))
        width = cw * span
        size = int(min(150, max(56, width / (max(4, len(g)) * 0.56))) * ctx.font_scale)
        cells_html.append(
            f'<div class="wc" style="left:{c * cw:.1f}px;top:{r * ch:.1f}px;width:{width:.1f}px;height:{ch:.1f}px">'
            f'<h1 class="w" style="font-size:{size}px" {hl_attrs(2, 54)}>{esc(g)}</h1></div>'
        )
    mr, mc = meta_cell
    css = base_css(ctx) + f"""
    .art {{ position:absolute; inset:0; overflow:hidden; z-index:1; }}
    .art img {{ object-position:{ctx.obj_pos}; }}
    .grid {{ position:absolute; inset:0; z-index:5; pointer-events:none; background-image:linear-gradient(90deg, {p.ground} 0 4px, transparent 4px), linear-gradient(180deg, {p.ground} 0 4px, transparent 4px); background-size:{cw:.1f}px {ch:.1f}px; background-position:-2px -2px; }}
    .wc {{ position:absolute; background:{p.ground}; z-index:10; padding:24px 26px; display:flex; align-items:flex-end; overflow:hidden; border:2px solid {p.ground}; }}
    .w {{ text-wrap:balance; font-family:{ctx.disp}; font-weight:{ctx.disp_weight}; line-height:0.9; letter-spacing:-0.02em; text-transform:{ctx.disp_case}; color:{p.ink}; }}
    .mc {{ position:absolute; left:{mc * cw:.1f}px; top:{mr * ch:.1f}px; width:{cw:.1f}px; height:{ch:.1f}px; background:{p.accent}; z-index:10; padding:24px 26px; display:flex; flex-direction:column; justify-content:space-between; color:{_pick(p)}; }}
    .mc .brand {{ position:static; color:inherit; }}
    .mc .meta {{ font-size:17px; color:inherit; }}
    """
    body = f"""
    <figure class="art"><img src="{ctx.assets.main_uri}" alt="" /></figure>
    <div class="grid"></div>
    {''.join(cells_html)}
    <div class="mc"><span class="brand" data-role="brand">ARTFOLIO</span><div class="meta" data-role="meta">{esc(ctx.credit)}<br/>{esc(ctx.museum)}</div></div>
    """
    return css, body


def _pick(p: PaletteSpec) -> str:
    return best_ink(p.accent, (p.ink, p.knockout_ink, _DARK_INK, _LIGHT_INK))[0]



EDITORIAL_LAYOUTS: dict[str, Callable[[EditorialContext], tuple[str, str]]] = {
    "sg_hanging_columns": sg_hanging_columns,
    "sg_bleed_module": sg_bleed_module,
    "sg_vertical_axis": sg_vertical_axis,
    "ql_horizon_low": ql_horizon_low,
    "mc_gallery_wall": mc_gallery_wall,
    "mc_opening_spread": mc_opening_spread,
    "mc_plate_label": mc_plate_label,
    "cf_two_fields": cf_two_fields,
    "cf_pigment_bands": cf_pigment_bands,
    "cf_soft_glow": cf_soft_glow,
    "bs_table_cover": bs_table_cover,
    "bs_spec_sheet": bs_spec_sheet,
    "ac_taped_print": ac_taped_print,
    "ac_loupe_evidence": ac_loupe_evidence,
    "ac_label_strips": ac_label_strips,
    "ac_mounted_proof": ac_mounted_proof,
    "lt_word_mosaic": lt_word_mosaic,
}

# Phase 6.1 studio engines share this registry (and every helper above), so the renderer,
# Creative Director and Studio need no new dispatch path. Imported last on purpose: the
# studio modules import helpers from this module.
from src.cover_lab.layouts_lab import load_lab_layouts  # noqa: E402

for _engine_id, _engine in load_lab_layouts().items():
    if _engine_id in EDITORIAL_LAYOUTS:
        raise ValueError(f"lab engine {_engine_id!r} shadows a Phase 6 engine")
    EDITORIAL_LAYOUTS[_engine_id] = _engine
