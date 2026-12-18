"""Four poster covers the owner picked from the V31 to V42 concept canvas (2026-12-18).

They need no person-written design spec: the curated copy (headline, kicker), the cover
work, its museum record fields and values measured from the image itself (``imagefx``:
the busiest region and the main colours). Each builder returns ``(css, body_html, ground)``
for a 1080 x 1350 page, like ``covers.py``. The ids keep the canvas numbers.
"""
from __future__ import annotations

import dataclasses
import math

from src.design_library_v2 import imagefx
from src.design_library_v2.model import PostData, Work
from src.design_library_v2.page import MONO, Rect, contain, crop, esc, plate, point_in_crop

BRAND = "ARTFOLIO"
INK = "#151515"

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
        f'<span style="font:500 23px/1.3 \'Hanken Grotesk\';display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden">{esc(v)}</span></div>'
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
<div class="abs col" style="bottom:60px">{table}</div>"""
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
