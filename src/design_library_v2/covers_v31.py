"""Twelve V31 cover concepts (exploration for the owner's canvas review, 2026-12-18).

Poster-like covers that need no person-written design spec: they use the curated copy
(headline, kicker), the cover work and museum record fields, plus measurements taken from
the image itself (``imagefx``: busiest region, main colours, halftone and duotone).
Each builder returns ``(css, body_html, ground)`` for a 1080 x 1350 page, like ``covers.py``.
Not wired anywhere: the concept script renders them for review only.
"""
from __future__ import annotations

import dataclasses
import math

from src.design_library_v2 import imagefx
from src.design_library_v2.model import PostData, Work
from src.design_library_v2.page import MONO, Rect, contain, crop, esc, plate, point_in_crop
from src.editorial_slides.engine import FONTS

BRAND = "ARTFOLIO"
PAPER = "#F2EDE3"
INK = "#151515"

_EXTRA_FONTS = [
    ("Anton", "Anton-Regular.ttf", "400"),
    ("Bebas Neue", "BebasNeue-Regular.ttf", "400"),
    ("Archivo Black", "ArchivoBlack-Regular.ttf", "400"),
    ("DM Serif Display", "DMSerifDisplay-Regular.ttf", "400"),
    ("Space Grotesk", "SpaceGrotesk-Variable.ttf", "300 700"),
    ("Syne", "Syne-Variable.ttf", "400 800"),
]


def extra_font_css() -> str:
    return "\n".join(f"@font-face{{font-family:'{fam}';src:url('{(FONTS / f).as_uri()}');font-weight:{wt};}}"
                     for fam, f, wt in _EXTRA_FONTS)


def _focus(w: Work) -> tuple[float, float]:
    return w.focal if w.focal != (0.5, 0.5) else imagefx.focus_point(w.image)


def _swap(w: Work, path) -> Work:
    return dataclasses.replace(w, image=path, img_w=0, img_h=0)


def _credit(w: Work) -> str:
    return f"{w.artist}, {w.credit}" if w.artist else w.credit


def _foot(color: str, right: str, *, top: int = 1286, left: int = 64, width: int = 952) -> str:
    return (f'<div class="abs" style="left:{left}px;top:{top}px;width:{width}px;display:flex;justify-content:space-between;'
            f'gap:24px;font:500 17px/1.3 {MONO};color:{color}"><span style="letter-spacing:0.24em;flex:none">{BRAND}</span>'
            f'<span style="text-align:right;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">{esc(right)}</span></div>')


# --------------------------------------------------------------------------- 31 Signal crop
def c31_signal_crop(p: PostData):
    _, sig, ink = imagefx.signal_for(p.cover.image)
    css = """
.hl{left:64px;top:930px;width:952px;height:250px;font:400 118px/0.94 'Anton';text-transform:uppercase;letter-spacing:0.005em;overflow:hidden}
.kk{left:64px;top:1196px;width:952px;height:72px;font:500 28px/1.2 'Space Grotesk';overflow:hidden}
"""
    body = f"""{crop(p.cover, Rect(0, 0, 1080, 900), focus=_focus(p.cover), zoom=2.0)}
<div class="abs" style="left:0;top:900px;width:1080px;height:450px;background:{sig}"></div>
<h1 class="abs hl" data-fit data-min="48" style="color:{ink}">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20" style="color:{ink}">{esc(p.kicker)}</p>
{_foot(ink, "Detail: " + _credit(p.cover))}"""
    return css, body, sig


# --------------------------------------------------------------------------- 32 Year cut-out
def c32_year_cutout(p: PostData):
    y = str(p.cover.year)
    fx, fy = _focus(p.cover)
    css = f"""
.hl{{left:64px;top:52px;width:952px;height:210px;font:400 76px/1.02 'DM Serif Display';color:{INK};overflow:hidden}}
.yr{{left:36px;top:250px;font:400 600px/0.8 'Anton';color:transparent;-webkit-background-clip:text;background-clip:text;
background-image:url('{p.cover.uri}');background-size:cover;background-position:{fx * 100:.0f}% {fy * 100:.0f}%}}
.side{{left:720px;top:820px;width:296px;height:420px;display:flex;flex-direction:column;justify-content:flex-end;gap:22px;color:{INK}}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<div class="abs yr" data-deco aria-label="{y}">{y[:2]}<br>{y[2:]}</div>
<div class="abs side"><p data-fit data-min="20" style="height:190px;overflow:hidden;font:italic 400 30px/1.2 'DM Serif Text'">{esc(p.kicker)}</p>
<p style="font:400 18px/1.4 {MONO}">{esc(_credit(p.cover))}</p></div>
{_foot(INK, p.cover.museum)}"""
    return css, body, PAPER


# --------------------------------------------------------------------------- 33 Halftone ink
def c33_halftone(p: PostData):
    _, sig, _ = imagefx.signal_for(p.cover.image)
    ink = sig if sig != "#F2C12E" else INK
    half = _swap(p.cover, imagefx.halftone(p.cover.image, ink, PAPER))
    css = """
.hl{left:64px;top:1000px;width:952px;height:210px;font:400 128px/0.9 'Bebas Neue';letter-spacing:0.01em;overflow:hidden}
.kk{left:64px;top:1214px;width:952px;height:44px;font:500 26px/1.3 'Space Grotesk';overflow:hidden}
"""
    body = f"""{crop(half, Rect(0, 0, 1080, 970), focus=_focus(p.cover), zoom=1.15)}
<div class="abs" style="left:64px;top:970px;width:952px;height:6px;background:{ink}"></div>
<h1 class="abs hl" data-fit data-min="50" style="color:{ink}">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20" style="color:{INK}">{esc(p.kicker)}</p>
{_foot(INK, _credit(p.cover))}"""
    return css, body, PAPER


# --------------------------------------------------------------------------- 34 Duotone
def c34_duotone(p: PostData):
    _, sig, _ = imagefx.signal_for(p.cover.image)
    dark = imagefx.darkest(p.cover.image)
    duo = _swap(p.cover, imagefx.duotone(p.cover.image, dark, sig))
    css = """
.hl{left:64px;top:64px;width:952px;height:220px;font:800 84px/0.98 'Syne';letter-spacing:-0.02em;color:#FFFFFF;overflow:hidden}
.kk{left:64px;top:296px;width:952px;height:40px;font:500 25px/1.3 'Space Grotesk';color:#FFFFFF;overflow:hidden}
"""
    body = f"""<div class="abs" style="left:0;top:0;width:1080px;height:370px;background:{dark}"></div>
{crop(duo, Rect(0, 370, 1080, 900), focus=_focus(p.cover), zoom=1.0)}
<div class="abs" style="left:0;top:1270px;width:1080px;height:80px;background:{dark}"></div>
<h1 class="abs hl" data-fit data-min="44">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
{_foot("#FFFFFF", _credit(p.cover), top=1298)}"""
    return css, body, dark


# --------------------------------------------------------------------------- 35 Torn strips
def c35_strips(p: PostData):
    box = Rect(60, 56, 960, 1000)
    w = p.cover
    fx, fy = _focus(w)
    ar = w.aspect
    if box.w / box.h > ar:
        iw, ih = box.w, box.w / ar
    else:
        ih, iw = box.h, box.h * ar
    left = min(0.0, max(box.w - iw, box.w / 2 - fx * iw))
    top = min(0.0, max(box.h - ih, box.h / 2 - fy * ih))
    sh, gap = 250, 14
    shifts = [(-30, -1.4), (24, 0.9), (-14, -0.7), (32, 1.2)]
    strips = []
    for i, (dx, rot) in enumerate(shifts):
        strips.append(
            f'<div class="clip" style="left:{box.x + dx:.0f}px;top:{box.y + i * (sh + gap):.0f}px;width:{box.w:.0f}px;height:{sh}px;'
            f'transform:rotate({rot}deg);box-shadow:0 6px 14px rgba(0,0,0,0.18)">'
            f'<img class="art" src="{esc(w.uri)}" alt="{esc(w.short)}" style="left:{left:.1f}px;top:{top - i * sh:.1f}px;'
            f'width:{iw:.1f}px;height:{ih:.1f}px"></div>')
    css = f"""
.lab{{left:36px;top:1000px;width:1008px;height:186px;background:#FBF8F1;transform:rotate(-1.6deg);box-shadow:0 8px 18px rgba(0,0,0,0.2)}}
.hl{{left:70px;top:1022px;width:940px;height:146px;font:400 60px/1.04 'Archivo Black';color:{INK};overflow:hidden;transform:rotate(-1.6deg)}}
.kk{{left:64px;top:1212px;width:952px;height:44px;font:500 25px/1.3 'Space Grotesk';color:{INK};overflow:hidden}}
"""
    body = "\n".join(strips) + f"""
<div class="abs lab"></div>
<h1 class="abs hl" data-fit data-min="34">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
{_foot(INK, _credit(w))}"""
    return css, body, "#E9E3D6"


# --------------------------------------------------------------------------- 36 Peephole
def c36_peephole(p: PostData):
    _, sig, ink = imagefx.signal_for(p.cover.image)
    css = """
.hl{left:64px;top:800px;width:952px;height:300px;font:900 92px/0.98 'Fraunces';letter-spacing:-0.02em;overflow:hidden}
.kk{left:64px;top:1120px;width:952px;height:80px;font:500 27px/1.3 'Space Grotesk';overflow:hidden}
"""
    hole = crop(p.cover, Rect(220, 96, 640, 640), focus=_focus(p.cover), zoom=2.3, style="border-radius:50%")
    body = f"""{hole}
<div class="abs" style="left:208px;top:84px;width:664px;height:664px;border-radius:50%;border:4px solid {ink}"></div>
<h1 class="abs hl" data-fit data-min="44" style="color:{ink}">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20" style="color:{ink}">{esc(p.kicker)}</p>
{_foot(ink, "Through the hole: " + _credit(p.cover))}"""
    return css, body, sig


# --------------------------------------------------------------------------- 37 Ruler
def c37_ruler(p: PostData):
    w = p.cover
    hcm, wcm = w.facts.height_cm, w.facts.width_cm
    r = contain(w, Rect(170, 330, 846, 690))
    ppc = r.w / wcm
    step = 1 if ppc >= 12 else 5 if ppc * 5 >= 12 else 10
    lab_step = next(s for s in (5, 10, 20, 25, 50, 100) if s * ppc >= 64)
    ticks = []
    for axis, length, origin in (("x", wcm, r.x), ("y", hcm, r.y)):
        c = 0
        while c <= length + 1e-6:
            pos = origin + c * ppc
            major = abs(c % lab_step) < 1e-6
            size = 22 if major else 11
            if axis == "x":
                ticks.append(f'<div class="abs" style="left:{pos - 1:.1f}px;top:{r.y - 18 - size:.0f}px;width:2px;height:{size}px;background:{INK}"></div>')
                if major:
                    ticks.append(f'<span class="abs tick" style="left:{pos - 40:.1f}px;top:{r.y - 72:.0f}px;width:80px;text-align:center">{c:g}</span>')
            else:
                ticks.append(f'<div class="abs" style="left:{r.x - 18 - size:.0f}px;top:{pos - 1:.1f}px;width:{size}px;height:2px;background:{INK}"></div>')
                if major:
                    ticks.append(f'<span class="abs tick" style="left:{r.x - 120:.0f}px;top:{pos - 12:.1f}px;width:68px;text-align:right">{c:g}</span>')
            c += step
    dims = w.dims
    css = f"""
.hl{{left:64px;top:52px;width:952px;height:170px;font:400 72px/1.02 'Instrument Serif';color:{INK};overflow:hidden}}
.tick{{font:500 17px/1 {MONO};color:{INK}}}
.dim{{left:64px;top:1080px;width:952px;height:150px;font:400 148px/1 'Bebas Neue';color:{INK};overflow:hidden;white-space:nowrap}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
{''.join(ticks)}
<span class="abs tick" style="left:{r.x - 120:.0f}px;top:{r.y - 72:.0f}px;width:68px;text-align:right">cm</span>
{plate(w, r, style="box-shadow:0 10px 24px rgba(0,0,0,0.18)")}
<div class="abs dim" data-fit data-min="60">{esc(dims)}</div>
{_foot(INK, f"{w.short}, {w.facts.medium or w.short_date}. {w.museum}")}"""
    return css, body, "#F4F1EA"


# --------------------------------------------------------------------------- 38 Tabloid
def c38_tabloid(p: PostData):
    red = "#C62A22"
    css = f"""
.bar{{left:0;top:0;width:1080px;height:118px;background:{red};display:flex;align-items:center;justify-content:space-between;padding:0 48px;
font:400 66px/1 'Anton';letter-spacing:0.08em;color:#FFFFFF}}
.hl{{left:48px;top:148px;width:984px;height:470px;font:400 150px/0.9 'Anton';text-transform:uppercase;color:{INK};overflow:hidden}}
.kk{{left:64px;top:1134px;width:720px;height:104px;padding:14px 20px;background:#F2C12E;transform:rotate(1.4deg);
font:400 30px/1.2 'Archivo Black';color:{INK};overflow:hidden}}
"""
    pic = crop(p.cover, Rect(150, 640, 840, 560), focus=_focus(p.cover), zoom=1.0,
               style="transform:rotate(-2.4deg);outline:14px solid #FFFFFF;box-shadow:0 18px 34px rgba(0,0,0,0.28)")
    body = f"""<div class="abs bar"><span>{BRAND}</span><span style="font-size:48px">{esc(p.cover.year or '')}</span></div>
<h1 class="abs hl" data-fit data-min="60">{esc(p.headline)}</h1>
{pic}
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
<div class="abs" style="left:64px;top:1290px;width:952px;font:500 17px/1.3 {MONO};color:{INK};text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{esc(_credit(p.cover))}</div>"""
    return css, body, "#FBFAF6"


# --------------------------------------------------------------------------- 39 Slice and table
def c39_slice_table(p: PostData):
    w = p.cover
    f = w.facts
    rows = [("Artist", w.artist + (f" ({p.life[0]} to {p.life[1]})" if p.life else "")), ("Title", w.short),
            ("Date", w.short_date), ("Medium", f.medium), ("Size", w.dims), ("Museum", w.museum)]
    rows = [(k, v) for k, v in rows if v][:6]
    table = "".join(
        f'<div style="display:flex;gap:18px;padding:12px 0;border-top:2px solid {INK}">'
        f'<span style="flex:none;width:118px;font:500 17px/1.5 {MONO};letter-spacing:0.08em;text-transform:uppercase">{esc(k)}</span>'
        f'<span style="font:500 23px/1.3 \'Hanken Grotesk\';overflow:hidden;white-space:nowrap;text-overflow:ellipsis">{esc(v)}</span></div>'
        for k, v in rows)
    css = f"""
.col{{left:424px;width:592px;color:{INK}}}
.hl{{top:118px;height:500px;font:800 78px/0.98 'Hanken Grotesk';letter-spacing:-0.03em;overflow:hidden}}
.kk{{top:640px;height:110px;font:italic 400 36px/1.2 'Instrument Serif';overflow:hidden}}
"""
    body = f"""{crop(w, Rect(0, 0, 376, 1350), focus=_focus(w), zoom=1.0)}
<span class="abs col" style="top:62px;font:500 17px {MONO};letter-spacing:0.24em">{BRAND}</span>
<h1 class="abs col hl" data-fit data-min="40">{esc(p.headline)}</h1>
<p class="abs col kk" data-fit data-min="22">{esc(p.kicker)}</p>
<div class="abs col" style="top:{1290 - 64 * len(rows):.0f}px">{table}</div>"""
    return css, body, "#ECE9E2"


# --------------------------------------------------------------------------- 40 Loupe
def c40_loupe(p: PostData):
    w = p.cover
    fx, fy = _focus(w)
    r = contain(w, Rect(64, 56, 952, 690))
    sx, sy = r.x + fx * r.w, r.y + fy * r.h
    lb = Rect(540, 600, 470, 470)
    lcx, lcy = lb.x + lb.w / 2, lb.y + lb.h / 2
    ang = math.degrees(math.atan2(lcy - sy, lcx - sx))
    length = max(0.0, math.hypot(lcx - sx, lcy - sy) - lb.w / 2 - 34)
    css = """
.hl{left:64px;top:800px;width:440px;height:330px;font:600 60px/1.02 'Fraunces';color:#FFFFFF;overflow:hidden}
.kk{left:64px;top:1146px;width:440px;height:100px;font:400 23px/1.3 'Space Grotesk';color:#D8D3CA;overflow:hidden}
"""
    body = f"""{plate(w, r)}
<div class="abs" style="left:{sx - 34:.0f}px;top:{sy - 34:.0f}px;width:68px;height:68px;border-radius:50%;border:4px solid #F2EDE3"></div>
<div class="abs" style="left:{sx:.0f}px;top:{sy - 2:.0f}px;width:{length + 34:.0f}px;height:4px;background:#F2EDE3;transform-origin:0 50%;transform:rotate({ang:.1f}deg) translateX(34px)"></div>
{crop(w, lb, focus=(fx, fy), zoom=3.0, style="border-radius:50%")}
<div class="abs" style="left:{lb.x - 8:.0f}px;top:{lb.y - 8:.0f}px;width:{lb.w + 16:.0f}px;height:{lb.h + 16:.0f}px;border-radius:50%;border:8px solid #F2EDE3"></div>
<h1 class="abs hl" data-fit data-min="36">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
{_foot("#F2EDE3", _credit(w), top=1290)}"""
    return css, body, "#161514"


# --------------------------------------------------------------------------- 41 Palette chips
def c41_palette(p: PostData):
    w = p.cover
    cols = imagefx.palette(w.image, 5)
    r = contain(w, Rect(64, 56, 952, 690))
    cw = (952 - 4 * 16) / 5
    chips = []
    for i, (hex_, share) in enumerate(cols):
        x = 64 + i * (cw + 16)
        chips.append(f'<div class="abs" style="left:{x:.1f}px;top:780px;width:{cw:.1f}px;height:170px;background:{hex_};'
                     f'box-shadow:inset 0 0 0 1px rgba(0,0,0,0.12)"></div>'
                     f'<span class="abs chip" style="left:{x:.1f}px;top:962px;width:{cw:.1f}px">{hex_}<br>{share * 100:.0f}%</span>')
    css = f"""
.chip{{font:500 18px/1.35 {MONO};color:{INK}}}
.hl{{left:64px;top:1040px;width:952px;height:160px;font:400 74px/1.02 'Instrument Serif';color:{INK};overflow:hidden}}
.kk{{left:64px;top:1206px;width:952px;height:40px;font:500 23px/1.3 'Space Grotesk';color:{INK};overflow:hidden}}
"""
    body = f"""{plate(w, r)}
{''.join(chips)}
<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
{_foot(INK, "Colours measured from " + w.short)}"""
    return css, body, "#F5F2EB"


# --------------------------------------------------------------------------- 42 Nine tiles
def c42_nine_tiles(p: PostData):
    w = p.cover
    _, sig, _ = imagefx.signal_for(w.image)
    gray = _swap(w, imagefx.grayscale(w.image))
    fx, fy = _focus(w)
    box = Rect(72, 64, 936, 936)
    gap, t = 12, (936 - 24) / 3
    ar = w.aspect
    if ar > 1:
        ih, iw = box.h, box.h * ar
    else:
        iw, ih = box.w, box.w / ar
    left = min(0.0, max(box.w - iw, box.w / 2 - fx * iw))
    top = min(0.0, max(box.h - ih, box.h / 2 - fy * ih))
    px, py = point_in_crop(w, box, (fx, fy), 1.0, (fx, fy))
    hot = (min(2, int((px - box.x) / (t + gap))), min(2, int((py - box.y) / (t + gap))))
    tiles = []
    for row in range(3):
        for col in range(3):
            src = w if (col, row) == hot else gray
            x, y = box.x + col * (t + gap), box.y + row * (t + gap)
            style = f"outline:8px solid {sig};z-index:2" if (col, row) == hot else ""
            tiles.append(f'<div class="clip" style="left:{x:.1f}px;top:{y:.1f}px;width:{t:.1f}px;height:{t:.1f}px;{style}">'
                         f'<img class="art" src="{esc(src.uri)}" alt="{esc(w.short)}" style="left:{left - col * (t + gap):.1f}px;'
                         f'top:{top - row * (t + gap):.1f}px;width:{iw:.1f}px;height:{ih:.1f}px"></div>')
    css = f"""
.hl{{left:72px;top:1040px;width:936px;height:160px;font:800 66px/1.0 'Bricolage Grotesque';letter-spacing:-0.03em;color:{INK};overflow:hidden}}
.kk{{left:72px;top:1208px;width:936px;height:40px;font:500 23px/1.3 'Space Grotesk';color:{INK};overflow:hidden}}
"""
    body = "".join(tiles) + f"""
<h1 class="abs hl" data-fit data-min="38">{esc(p.headline)}</h1>
<p class="abs kk" data-fit data-min="20">{esc(p.kicker)}</p>
{_foot(INK, _credit(w), left=72, width=936)}"""
    return css, body, "#EEEAE2"


CONCEPTS = {
    "V31": ("Signal crop", "A detail fills the frame, the headline sits on one flat signal colour.", c31_signal_crop, []),
    "V32": ("Year cut-out", "The cover's year, set huge, is the only window onto the work.", c32_year_cutout, ["year"]),
    "V33": ("One-ink halftone", "The work redrawn as a single-colour dot screen, like a cheap print.", c33_halftone, []),
    "V34": ("Duotone", "Two colours only: a deep tone from the work and a signal colour.", c34_duotone, []),
    "V35": ("Torn strips", "The work cut into four shifted strips, the headline on a paper slip.", c35_strips, []),
    "V36": ("Peephole", "A flat colour page with one round hole onto the busiest detail.", c36_peephole, []),
    "V37": ("Ruler", "The work between two centimetre rulers; its museum size is the big number.", c37_ruler, ["size"]),
    "V38": ("Tabloid", "Front page: shouting headline, tilted photo, a yellow sticker.", c38_tabloid, []),
    "V39": ("Slice and table", "A tall slice of the work beside a Swiss-style record table.", c39_slice_table, []),
    "V40": ("Loupe", "The whole work, and a magnifier lifting its busiest detail.", c40_loupe, []),
    "V41": ("Paint chips", "Five colours measured from the image, as paint chips with their share.", c41_palette, []),
    "V42": ("Nine tiles", "Nine grey tiles; only the one holding the detail keeps its colour.", c42_nine_tiles, []),
}


def missing(design_id: str, p: PostData) -> list[str]:
    need = CONCEPTS[design_id][3]
    out = []
    if "year" in need and not p.cover.year:
        out.append("cover year")
    if "size" in need and not (p.cover.facts.height_cm and p.cover.facts.width_cm):
        out.append("cover size in cm")
    return out
