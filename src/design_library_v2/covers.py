"""Fifteen V2 covers (owner review of the 30-design canvas, 2026-12-14).

Each builder takes a ``PostData`` and returns ``(css, body_html, ground)`` for a 1080 x 1350
page. Requirements (which data a builder needs) live in ``registry.py``; a builder may assume
them. Cover metadata text keeps the Cover Lab minimum of 17 px.
"""
from __future__ import annotations

import math
import re

from src.design_library_v2.model import PostData, Work, numbers_to_words, viewer_date, viewer_text
from src.design_library_v2.page import MONO, Rect, contain, contain_bottom, crop, esc, plate

BRAND = "ARTFOLIO"


def _credit(w: Work) -> str:
    return f"{w.credit}" if w.short_date else w.short


def _surname(name: str | None) -> str:
    from src.editorial_slides.work import surname
    return surname(name or "") if name else ""


def _absent_year(p: PostData) -> int | None:
    a = p.absent or {}
    try:
        return int(a.get("year")) if a.get("year") else None
    except (TypeError, ValueError):
        return None


def _absent_date(p: PostData) -> str:
    a = p.absent or {}
    return viewer_date(str(a.get("date") or a.get("year") or ""))


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def label(p: PostData, w: Work) -> str:
    """Shortest viewer name for a work: the design spec's board label, else the short title."""
    lab = (p.data.get("board_labels") or {}).get(w.cid)
    return viewer_text(lab) if lab else w.short


# --------------------------------------------------------------------------- 01 Redacted
def c01_redacted(p: PostData):
    word = str(p.absent["redact"])
    hl = esc(p.headline)
    hl = re.sub(rf"\b{re.escape(esc(word))}\b", f'<span class="bar" data-deco aria-label="redacted">{esc(word)}</span>', hl, count=1)
    r = contain_bottom(p.cover, Rect(468, 600, 540, 678))
    css = """
.hl{left:72px;top:72px;width:936px;height:500px;font:800 128px/0.92 'Bricolage Grotesque';letter-spacing:-0.04em;color:#111;overflow:hidden}
.bar{background:#111;color:#111;padding:0 0.04em}
.side{left:72px;bottom:72px;width:360px;display:flex;flex-direction:column;gap:22px;font-family:%s;color:#111}
""" % MONO
    body = f"""<h1 class="abs hl" data-fit data-min="64">{hl}</h1>
{plate(p.cover, r)}
<div class="abs side"><p style="font-size:21px;line-height:1.45">{esc(p.absent.get('note') or '')}</p>
<span style="font-size:17px;line-height:1.4;color:#4A4740">{esc(_credit(p.cover))}<br>{esc(p.cover.museum)}</span>
<span style="font-size:18px;font-weight:500;letter-spacing:0.24em">{BRAND}</span></div>"""
    return css, body, "#EEEBE4"


# --------------------------------------------------------------------------- 02 Slider
def _before_after(p: PostData) -> tuple[Work, Work] | None:
    ay = _absent_year(p)
    if ay is None:
        return None
    before = [w for w in p.all_works if w.year and w.year < ay]
    after = [w for w in p.all_works if w.year and w.year >= ay]
    if not before or not after:
        return None
    left = before[0]
    right = p.cover if p.cover in after else after[-1]
    return left, right


def c02_slider(p: PostData):
    left, right = _before_after(p)
    ay = _absent_year(p)
    css = f"""
.band{{left:0;top:0;width:1080px;height:316px;padding:56px 72px;display:flex;flex-direction:column;gap:14px}}
.meta{{display:flex;justify-content:space-between;font:400 18px {MONO};color:#C9C6BD}}
.hl{{height:190px;font:700 84px/1 'Instrument Sans';letter-spacing:-0.03em;color:#F4F2EC;overflow:hidden}}
.chip{{position:absolute;top:1236px;padding:10px 16px;background:#F4F2EC;color:#101014;font:600 22px 'Instrument Sans'}}
.knob{{left:472px;top:768px;width:136px;height:136px;border-radius:50%;background:#F4F2EC;color:#101014;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;font:500 19px {MONO}}}
"""
    life = p.life
    meta_left = f"{p.artist}, {life[0]} to {life[1]}" if p.artist and life else (p.artist or "")
    body = f"""<div class="abs band"><div class="meta"><span>{esc(meta_left)}</span><span style="letter-spacing:0.24em;color:#F4F2EC">{BRAND}</span></div>
<h1 class="hl" data-fit data-min="48">{esc(p.headline)}</h1></div>
{crop(left, Rect(0, 316, 540, 1034))}
{crop(right, Rect(540, 316, 540, 1034))}
<div class="abs" style="left:537px;top:316px;width:6px;height:1034px;background:#F4F2EC"></div>
<div class="abs knob"><svg width="56" height="20" viewBox="0 0 56 20" aria-hidden="true"><path d="M12 2 L3 10 L12 18 M44 2 L53 10 L44 18" fill="none" stroke="#101014" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg><span>{ay}</span></div>
<span class="chip" style="left:48px">Before · {esc(left.short_date)}</span>
<span class="chip" style="right:48px">After · {esc(right.short_date)}</span>"""
    return css, body, "#101014"


# --------------------------------------------------------------------------- 03 Contents
def c03_contents(p: PostData):
    rows = []
    ay = _absent_year(p)
    placed = False
    for i, w in enumerate(p.works, start=2):
        if ay and not placed and w.year and w.year >= ay:
            rows.append(("", p.absent.get("label") or p.absent.get("title"), "not included", True))
            placed = True
        rows.append((f"{i:02d}", w.short, w.short_date, False))
    if ay and not placed:
        rows.append(("", p.absent.get("label") or p.absent.get("title"), "not included", True))
    rows.append(("01", f"The cover, {p.cover.short}", p.cover.short_date, None))
    fs = 29 if len(rows) <= 8 else max(22, 29 - 2 * (len(rows) - 8))
    items = []
    for num, title, date, kind in rows:
        style = ' style="color:#8A8173;font-style:italic"' if kind is True else (' style="font-style:italic"' if kind is None else "")
        items.append(f'<div class="row"{style}><span class="n">{esc(num)}</span><span class="t">{esc(title)}</span>'
                     f'<span class="lead"></span><span>{esc(date)}</span></div>')
    r = contain(p.cover, Rect(728, 96, 256, 303))
    css = f"""
.top{{left:96px;top:96px;width:580px;height:303px;display:flex;flex-direction:column;gap:20px}}
.hl{{flex:1;font:400 76px/1.02 'Libre Caslon Display';color:#221D17;overflow:hidden}}
.list{{left:96px;top:460px;width:888px;display:flex;flex-direction:column;gap:22px;font:400 {fs}px 'Libre Caslon Text';color:#221D17}}
.row{{display:flex;align-items:baseline;gap:14px}}
.n{{width:44px;flex:none}}
.t{{max-width:640px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.lead{{flex:1;border-bottom:2px dotted #8A8173;min-width:24px}}
.foot{{left:96px;right:96px;bottom:96px;display:flex;justify-content:space-between;align-items:baseline;font:400 18px 'Libre Caslon Text';color:#5A5247}}
"""
    museums = p.museums
    where = f"All works: {museums[0]}" if len(museums) == 1 else f"Works from {len(museums)} museums"
    body = f"""<div class="abs top"><span style="font:italic 400 28px 'Libre Caslon Text';color:#5A5247">Contents</span>
<h1 class="hl" data-fit data-min="40">{esc(p.headline)}</h1></div>
{plate(p.cover, r)}
<div class="abs list">{''.join(items)}</div>
<div class="abs foot"><span style="letter-spacing:0.3em;color:#221D17">{BRAND}</span><span style="font-style:italic">{esc(where)}</span></div>"""
    return css, body, "#F7F3EA"


# --------------------------------------------------------------------------- 04 Accession
def c04_accession(p: PostData):
    c, f = p.cover, p.cover.facts
    life = p.life
    fields = [("Artist", f"{c.artist}, {life[0]} to {life[1]}" if life else c.artist), ("Title", c.short),
              ("Date", c.date), ("Medium", f.medium), ("Size", c.dims), ("Credit", f.credit_line)]
    rows = "".join(f'<div class="f"><span class="k">{k}</span><span>{esc(viewer_text(v))}</span></div>' for k, v in fields if v)
    r = contain(c, Rect(72, 350, 520, 606))
    css = f"""
.lab{{left:72px;top:72px;font:400 18px {MONO};color:#A9A69C}}
.num{{left:64px;top:104px;width:944px;height:190px;overflow:hidden}}
.num span{{font:800 160px/1 'Archivo';font-stretch:125%;letter-spacing:-0.03em;color:#F1EEE6}}
.fields{{left:632px;top:350px;width:376px;height:606px;display:flex;flex-direction:column;gap:22px;font:400 18px/1.4 {MONO};color:#F1EEE6;overflow:hidden}}
.f{{display:flex;flex-direction:column;gap:4px}} .k{{color:#A9A69C}}
.hl{{left:72px;top:996px;width:936px;height:220px;font:800 72px/1 'Archivo';font-stretch:110%;letter-spacing:-0.025em;color:#F1EEE6;overflow:hidden}}
.foot{{left:72px;right:72px;top:1252px;display:flex;justify-content:space-between;font:400 18px {MONO};color:#A9A69C}}
"""
    body = f"""<span class="abs lab">Accession number, {esc(c.museum)}</span>
<div class="abs num"><span data-fitw data-max="170" data-min="80">{esc(f.accession)}</span></div>
{plate(c, r)}
<div class="abs fields" data-fit data-min="17">{rows}</div>
<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em;color:#F1EEE6">{BRAND}</span><span>One record, then {numbers_to_words(len(p.works))} more</span></div>"""
    return css, body, "#0E0F0C"


# --------------------------------------------------------------------------- 05 Year dots
def c05_year_dots(p: PostData):
    born, died = p.life
    years = list(range(born, died + 1))
    rows = math.ceil(len(years) / 10)
    area_h = 1350 - 72 - 180 - 44 - 66 - 60 - 72
    gap = 22
    cell = int(min(64, (area_h - (rows - 1) * gap) / rows))
    work_years = {w.year for w in p.works if w.year}
    ay = _absent_year(p)
    out = []
    for r in range(rows):
        cells = []
        for c in range(10):
            i = r * 10 + c
            if i >= len(years):
                cells.append(f'<div class="cell" style="width:{cell}px;height:{cell}px"></div>')
                continue
            y = years[i]
            if y == p.cover.year:
                inner = crop(p.cover, Rect(0, 0, cell, cell), style="position:relative;border-radius:50%")
            elif ay and y == ay:
                inner = f'<div style="width:{cell}px;height:{cell}px;border-radius:50%;border:3px dashed #B4372A"></div>'
            elif y in work_years:
                inner = f'<div style="width:{cell}px;height:{cell}px;border-radius:50%;background:#1C1A16"></div>'
            else:
                d = max(8, cell // 4)
                inner = f'<div style="width:{d}px;height:{d}px;border-radius:50%;background:#B3AC9D"></div>'
            cells.append(f'<div class="cell" style="width:{cell}px;height:{cell}px">{inner}</div>')
        out.append(f'<div class="row"><span class="lab">{born + r * 10}</span>{"".join(cells)}</div>')
    legend = ['<span class="lg"><span class="sw" style="background:#1C1A16"></span>A work in this post</span>']
    if ay:
        legend.append(f'<span class="lg"><span class="sw" style="border:2px dashed #B4372A"></span>{ay}, {esc(p.absent.get("label") or "left out")}</span>')
    legend.append(f'<span class="lg"><span class="sw" style="width:10px;height:10px;background:#B3AC9D"></span>'
                  f'One year of {esc(_surname(p.artist) or "the artist")}\'s life</span>')
    css = f"""
.hl{{left:72px;top:72px;width:936px;height:160px;font:400 72px/1.05 'Young Serif';color:#1C1A16;overflow:hidden}}
.grid{{left:72px;top:276px;display:flex;flex-direction:column;gap:{gap}px}}
.row{{display:flex;align-items:center;gap:{gap}px}}
.lab{{width:64px;font:400 17px {MONO};color:#5C574C}}
.cell{{display:flex;align-items:center;justify-content:center;position:relative}}
.legend{{left:72px;bottom:150px;display:flex;gap:36px;align-items:center;font:400 18px {MONO};color:#3E3A32}}
.lg{{display:flex;align-items:center;gap:10px}} .sw{{display:inline-block;width:22px;height:22px;border-radius:50%}}
.foot{{left:72px;right:72px;bottom:72px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#5C574C}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<div class="abs grid">{''.join(out)}</div>
<div class="abs legend">{''.join(legend)}</div>
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em;color:#1C1A16">{BRAND}</span><span>{esc(p.artist)}, {born} to {died}</span></div>"""
    return css, body, "#F2EFE6"


# --------------------------------------------------------------------------- 06 Tissue
def c06_tissue(p: PostData):
    r = contain(p.cover, Rect(140, 120, 800, 940))
    t = Rect(r.x - 20, r.y - 20, r.w + 40, r.h + 40)
    p1 = (t.w, t.h * 0.62)
    p2 = (t.w * 0.62, t.h)
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    k = ((t.w - p1[0]) * dx + (t.h - p1[1]) * dy) / (dx * dx + dy * dy)
    fx, fy = p1[0] + k * dx, p1[1] + k * dy
    cx, cy = 2 * fx - t.w, 2 * fy - t.h
    poly_cut = f"polygon(0 0,{t.w:.0f}px 0,{p1[0]:.0f}px {p1[1]:.0f}px,{p2[0]:.0f}px {p2[1]:.0f}px,0 {t.h:.0f}px)"
    poly_flap = f"polygon({p1[0]:.0f}px {p1[1]:.0f}px,{p2[0]:.0f}px {p2[1]:.0f}px,{cx:.0f}px {cy:.0f}px)"
    css = """
.ttl{display:flex;flex-direction:column;align-items:center;gap:20px;text-align:center;color:#2A251E}
.hl{font:italic 400 76px/1.02 'EB Garamond';overflow:hidden;width:100%}
.cap{left:72px;width:936px;display:flex;flex-direction:column;align-items:center;gap:8px;text-align:center;color:#2A251E}
"""
    tx, tw = r.x + 50, r.w - 100
    body = f"""{plate(p.cover, r)}
<div class="abs" style="left:{t.x:.0f}px;top:{t.y:.0f}px;width:{t.w:.0f}px;height:{t.h:.0f}px;background:rgba(250,248,243,0.8);clip-path:{poly_cut}"></div>
<div class="abs" style="left:{t.x:.0f}px;top:{t.y:.0f}px;width:{t.w:.0f}px;height:{t.h:.0f}px;background:#ECE6D8;clip-path:{poly_flap}"></div>
<div class="abs ttl" style="left:{tx:.0f}px;top:{t.y + t.h * 0.14:.0f}px;width:{tw:.0f}px">
<span style="font:400 20px 'EB Garamond';letter-spacing:0.32em">{BRAND}</span>
<h1 class="hl" data-fit data-min="40" style="height:{min(300, t.h * 0.34):.0f}px">{esc(p.headline)}</h1>
<span style="font:400 26px 'EB Garamond'">{esc(p.kicker)}</span></div>
<div class="abs cap" style="top:{min(1180, t.y + t.h + 40):.0f}px"><span style="font:italic 400 26px 'EB Garamond'">{esc(_credit(p.cover))}</span>
<span style="font:400 20px 'EB Garamond';color:#5E5649">{esc(p.cover.museum)}</span></div>"""
    return css, body, "#F1ECE0"


# --------------------------------------------------------------------------- 07 Footnotes
def footnote_plan(p: PostData) -> list[tuple[int, str]]:
    """(anchor index in headline, note text) for each note that has an anchor, in reading order."""
    hl = p.headline
    notes: list[tuple[int, str]] = []
    life = p.life
    if p.artist and life:
        for token in sorted(p.artist.replace(",", " ").split(), key=len, reverse=True):
            m = re.search(rf"\b{re.escape(token)}\b", hl)
            if len(token) > 3 and m:
                notes.append((m.end(), f"{p.artist} lived from {life[0]} to {life[1]}."))
                break
    a = p.absent or {}
    if a.get("redact") and a.get("footnote"):
        m = re.search(rf"\b{re.escape(str(a['redact']))}\b", hl)
        if m:
            notes.append((m.end(), str(a["footnote"])))
    c, f = p.cover, p.cover.facts
    parts = [f"{c.credit}."]
    tech = ", ".join(x for x in (f.medium and viewer_text(f.medium.split(";")[0]), c.dims) if x)
    if tech:
        parts.append(_cap(tech) + ".")
    parts.append(f"{c.museum}{', ' + f.accession if f.accession else ''}.")
    notes.append((len(hl.rstrip(" .")), " ".join(parts)))
    return sorted(notes, key=lambda n: n[0])


def c07_footnotes(p: PostData):
    plan = footnote_plan(p)
    hl = p.headline
    out, last = [], 0
    for i, (pos, _) in enumerate(plan, start=1):
        out.append(esc(hl[last:pos]))
        out.append(f'<sup class="fn">{i}</sup>')
        last = pos
    out.append(esc(hl[last:]))
    notes = "".join(f'<p><span class="fn">{i}</span>&nbsp; {esc(t)}</p>' for i, (_, t) in enumerate(plan, start=1))
    r = contain_bottom(p.cover, Rect(598, 470, 410, 478))
    css = f"""
.hl{{left:80px;top:80px;width:920px;height:380px;font:400 104px/1 'Literata';letter-spacing:-0.02em;color:#1A1A1A;overflow:hidden}}
sup.fn{{font-size:0.36em;color:#B0281E;vertical-align:super;line-height:0}}
span.fn{{color:#B0281E}}
.fig{{left:80px;top:860px;width:480px;display:flex;flex-direction:column;gap:12px;font:400 18px {MONO};color:#55524B}}
.notes{{left:80px;top:990px;width:920px;height:240px;display:flex;flex-direction:column;gap:12px;font:400 20px/1.4 'Literata';color:#1A1A1A;overflow:hidden}}
.brand{{left:80px;bottom:72px;font:500 18px {MONO};letter-spacing:0.24em;color:#1A1A1A}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="56">{''.join(out)}</h1>
{plate(p.cover, r)}
<div class="abs fig"><span>Fig. {len(plan)}</span><span>{esc(p.kicker)}</span></div>
<div class="abs notes" data-fit data-min="17">{notes}</div>
<span class="abs brand">{BRAND}</span>"""
    return css, body, "#FBFAF6"


# --------------------------------------------------------------------------- 08 Strips
def c08_strips(p: PostData):
    works = p.all_works[:9]
    ay = _absent_year(p)
    slots: list[Work | None] = []
    placed = False
    for w in works:
        if ay and not placed and w.year and w.year >= ay:
            slots.append(None)
            placed = True
        slots.append(w)
    span = p.span()
    lines = p.data.get("statement")
    if not lines:
        noun = p.data.get("noun", "works")
        lines = [f"{_cap(numbers_to_words(len(works)))} {noun}."]
        if span and span[1] > span[0]:
            lines.append(f"{_cap(numbers_to_words(span[1] - span[0]))} years.")
        if ay:
            lines.append(f"One {p.absent.get('label') or 'work'} left out.")
    n = len(slots)
    gap = 10
    sw = (936 - gap * (n - 1)) / n
    strips, labels = [], []
    for i, w in enumerate(slots):
        x = 72 + i * (sw + gap)
        if w is None:
            strips.append(f'<div class="abs" style="left:{x:.1f}px;top:520px;width:{sw:.1f}px;height:620px;border:3px dashed #17151F"></div>')
            labels.append((x, str(ay)))
        else:
            strips.append(crop(w, Rect(x, 520, sw, 620)))
            labels.append((x, str(w.year or "")))
    lab = "".join(f'<span class="abs yl" style="left:{x:.1f}px">{esc(t)}</span>' for x, t in labels)
    css = f"""
.top{{left:72px;top:72px;font:400 19px {MONO};color:#17151F}}
.hl{{left:72px;top:120px;width:936px;height:360px;font:800 88px/1 'Schibsted Grotesk';letter-spacing:-0.035em;color:#17151F;overflow:hidden}}
.yl{{top:1152px;font:400 17px {MONO};color:#17151F}}
.foot{{left:72px;right:72px;bottom:72px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#17151F}}
"""
    museums = p.museums
    body = f"""<span class="abs top">{esc(p.headline)}</span>
<h1 class="abs hl" data-fit data-min="48">{'<br>'.join(esc(line) for line in lines)}</h1>
{''.join(strips)}{lab}
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em">{BRAND}</span><span>{esc(museums[0] if len(museums) == 1 else f'{len(museums)} museums')}</span></div>"""
    return css, body, "#E2DFEE"


# --------------------------------------------------------------------------- 09 Lookbook
def c09_lookbook(p: PostData):
    lb = p.data["lookbook"]
    focus = tuple(lb.get("focus") or p.cover.focal)
    css = """
.card{left:48px;bottom:48px;width:560px;padding:40px 44px;background:#F7F4EE;display:flex;flex-direction:column;gap:18px;color:#1B1816}
.hl{font:400 58px/1.02 'Italiana';max-height:190px;overflow:hidden}
"""
    body = f"""{crop(p.cover, Rect(0, 0, 1080, 1350), focus=focus, zoom=float(lb.get('zoom', 1.6)))}
<div class="abs card"><span style="font:500 17px 'Jost';letter-spacing:0.4em">{BRAND}</span>
<h1 class="hl" data-fit data-min="34">{esc(p.headline)}</h1>
<p style="font:400 21px/1.45 'Jost'">{esc(lb['text'])}</p>
<span style="font:400 17px 'Jost';color:#5B544B">{esc(p.cover.short)}. {esc(p.cover.museum)}</span></div>"""
    return css, body, "#E8E1D3"


# --------------------------------------------------------------------------- 10 Broadsheet
def c10_broadsheet(p: PostData):
    paras = p.paragraphs[:3]
    span = p.span()
    sur = _surname(p.artist)
    museums = p.museums
    left = f"{sur} edition" if sur else "Artfolio edition"
    mid = f"{_cap(numbers_to_words(len(p.works) + 1))} works"
    if span and span[1] > span[0]:  # a single year is no range, and the credit gives its exact date
        mid += f", {span[0]} to {span[1]}"
    right = museums[0] if len(museums) == 1 else f"{len(museums)} museums"
    r = contain(p.cover, Rect(64, 470, 560, 690))
    css = """
.mast{left:64px;right:64px;top:52px;text-align:center;font:700 112px/1 'UnifrakturCook';color:#1E1B16}
.date{left:64px;right:64px;top:180px;border-top:3px solid #1E1B16;border-bottom:1px solid #1E1B16;padding:8px 0;display:flex;justify-content:space-between;font:400 18px 'Old Standard TT';color:#1E1B16}
.hl{left:64px;right:64px;top:232px;height:170px;text-align:center;font:700 76px/1.04 'Old Standard TT';color:#1E1B16;overflow:hidden}
.sub{left:64px;right:64px;top:410px;text-align:center;font:italic 400 28px 'Old Standard TT';color:#1E1B16;white-space:nowrap;overflow:hidden}
.text{left:656px;right:64px;top:470px;height:800px;display:flex;flex-direction:column;gap:16px;font:400 20px/1.42 'Old Standard TT';text-align:justify;color:#1E1B16;overflow:hidden}
"""
    body = f"""<div class="abs mast">Artfolio</div>
<div class="abs date"><span>{esc(left)}</span><span>{esc(mid)}</span><span>{esc(right)}</span></div>
<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<p class="abs sub" data-fitw data-max="28" data-min="18">{esc(p.kicker)}</p>
{plate(p.cover, Rect(r.x, 470, r.w, r.h))}
<p class="abs" style="left:64px;top:{470 + r.h + 10:.0f}px;font:italic 400 18px 'Old Standard TT';color:#1E1B16">{esc(_credit(p.cover))}.</p>
<div class="abs text" data-fit data-min="17">{''.join(f'<p>{esc(t)}</p>' for t in paras)}<p style="font-style:italic">Continued on the next slide.</p></div>"""
    return css, body, "#ECE6D8"


# --------------------------------------------------------------------------- 11 Age
def c11_age(p: PostData):
    born, _ = p.life
    age = p.cover.year - born
    sur = _surname(p.artist) or p.artist
    line = p.data.get("age_line") or f"{p.cover.credit}. {sur} was about {numbers_to_words(age)}."
    r = contain(p.cover, Rect(560, 380, 448, 560))
    css = f"""
.num{{left:-36px;top:180px;font:900 1000px/1 'Bodoni Moda';letter-spacing:-0.06em;color:#CF9A22}}
.hl{{left:72px;top:64px;width:900px;height:150px;font:500 68px/1.02 'Bodoni Moda';letter-spacing:-0.01em;color:#1B1610;overflow:hidden}}
.line{{left:72px;top:1040px;width:640px;height:190px;font:italic 500 38px/1.15 'Bodoni Moda';color:#1B1610;overflow:hidden}}
.foot{{left:72px;right:72px;top:1258px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#1B1610}}
"""
    body = f"""<span class="abs num" aria-hidden="true" data-deco>{age}</span>
<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
{plate(p.cover, r)}
<p class="abs line" data-fit data-min="24">{esc(line)}</p>
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em">{BRAND}</span><span>{esc(p.cover.short)}. {esc(p.cover.museum)}</span></div>"""
    return css, body, "#E6B33A"


# --------------------------------------------------------------------------- 12 Empty frame
def c12_empty_frame(p: PostData):
    a = p.absent
    ar = float(a["width_cm"]) / float(a["height_cm"])
    box = Rect(130, 300, 820, 554)
    if box.w / box.h > ar:
        fh, fw = box.h, box.h * ar
    else:
        fw, fh = box.w, box.w / ar
    fx, fy = box.x + (box.w - fw) / 2, box.y + (box.h - fh) / 2
    from src.design_library_v2.records import cm_text
    dims = cm_text(float(a["height_cm"]), float(a["width_cm"]))
    pair = _before_after(p)
    small = ""
    if pair:
        before, after = pair
        rb = contain_bottom(before, Rect(520, 990, 240, 190))
        ra = contain_bottom(after, Rect(790, 940, 200, 240))
        small = (f"{plate(before, rb)}{plate(after, ra)}"
                 f'<span class="abs sm" style="left:{rb.x:.0f}px">Before, {esc(before.short_date)}</span>'
                 f'<span class="abs sm" style="left:{ra.x:.0f}px">After, {esc(after.short_date)}</span>')
    css = f"""
.hl{{left:72px;top:72px;width:936px;height:190px;text-align:center;font:500 80px/1 'Cormorant Garamond';color:#EFE9DC;overflow:hidden}}
.label{{left:130px;top:{fy + fh + 30:.0f}px;width:330px;padding:16px 20px;background:#F4F0E6;color:#22251F;display:flex;flex-direction:column;gap:4px;font:400 17px/1.35 {MONO}}}
.sm{{top:1192px;font:400 17px {MONO};color:#EFE9DC}}
.foot{{left:72px;right:72px;top:1262px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#C9C3B4}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<div class="abs" style="left:{fx:.0f}px;top:{fy:.0f}px;width:{fw:.0f}px;height:{fh:.0f}px;border:3px dashed #EFE9DC"></div>
<div class="abs label"><span style="font-weight:500">{esc(a.get('label') or a.get('title'))}</span><span>{esc(_absent_date(p))}, {esc(dims)}</span><span>Not in this post</span></div>
{small}
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em;color:#EFE9DC">{BRAND}</span><span>{esc(p.cover.museum)}</span></div>"""
    return css, body, "#38433A"


# --------------------------------------------------------------------------- 13 Notebook
def c13_notebook(p: PostData):
    notes = [str(n) for n in p.data["notes"]][:5]
    r = contain(p.cover, Rect(170, 340, 520, 606))
    css = f"""
.grid{{left:0;top:0;width:1080px;height:1350px;background-color:#F6F4EC;background-image:linear-gradient(rgba(70,110,160,0.16) 1px,transparent 1px),linear-gradient(90deg,rgba(70,110,160,0.16) 1px,transparent 1px);background-size:36px 36px}}
.hl{{left:150px;top:64px;width:860px;height:230px;font:700 100px/0.95 'Caveat';color:#1F3A8A;overflow:hidden}}
.notes{{left:740px;top:360px;width:290px;height:600px;display:flex;flex-direction:column;gap:30px;font:500 42px/1.05 'Caveat';color:#1F3A8A;overflow:hidden}}
.tape{{width:150px;height:44px;background:rgba(236,226,186,0.8)}}
.foot{{left:150px;right:72px;top:1250px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#2B3550}}
"""
    red = ' style="color:#B23A2C"'
    note_html = "".join(f'<span{red if i == len(notes) - 1 else ""}>{esc(n)}</span>' for i, n in enumerate(notes))
    body = f"""<div class="abs grid"></div>
<div class="abs" style="left:118px;top:0;width:2px;height:1350px;background:#D9776B"></div>
<h1 class="abs hl" data-fit data-min="56">{esc(p.headline)}</h1>
{plate(p.cover, r, style='transform:rotate(-2deg)')}
<div class="abs tape" style="left:{r.x - 40:.0f}px;top:{r.y - 22:.0f}px;transform:rotate(-24deg)"></div>
<div class="abs tape" style="left:{r.x + r.w - 100:.0f}px;top:{r.y - 28:.0f}px;transform:rotate(20deg)"></div>
<div class="abs notes" data-fit data-min="28">{note_html}</div>
<p class="abs" style="left:150px;top:{r.y + r.h + 50:.0f}px;width:520px;font:500 40px/1.05 'Caveat';color:#1F3A8A">{esc(p.kicker)}</p>
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em">{BRAND}</span><span>{esc(_credit(p.cover))}. {esc(p.cover.museum)}</span></div>"""
    return css, body, "#F6F4EC"


# --------------------------------------------------------------------------- 14 Fan
def c14_fan(p: PostData):
    f = p.cover.facts
    what = ", ".join(x for x in ((f.medium or "").split(";")[0].strip().lower() or None, p.cover.dims) if x)
    note = f"Shown here in the shape of an uchiwa fan. The work itself is {what}." if what else \
        "Shown here in the shape of an uchiwa fan."
    css = f"""
.hl{{left:72px;top:64px;width:936px;height:150px;text-align:center;font:400 64px/1.1 'Gilda Display';color:#F1EADB;overflow:hidden}}
.fan{{left:210px;top:236px;width:660px;height:620px;border-radius:50% 50% 47% 47% / 52% 52% 48% 48%;overflow:hidden;border:6px solid #C9A66B}}
.note{{left:140px;top:1150px;width:800px;text-align:center;font:400 24px/1.4 'Gilda Display';color:#D9D1BF}}
.foot{{left:72px;right:72px;top:1262px;display:flex;justify-content:space-between;font:400 17px {MONO};color:#D9D1BF}}
"""
    body = f"""<h1 class="abs hl" data-fit data-min="40">{esc(p.headline)}</h1>
<div class="abs" style="left:523px;top:820px;width:34px;height:300px;border-radius:17px;background:#C9A66B"></div>
<div class="abs" style="left:505px;top:830px;width:70px;height:26px;border-radius:6px;background:#A9844A"></div>
{crop(p.cover, Rect(210, 236, 660, 620), cls='fan', style='position:absolute')}
<p class="abs note">{esc(note)}</p>
<div class="abs foot"><span style="font-weight:500;letter-spacing:0.24em;color:#F1EADB">{BRAND}</span><span>{esc(p.cover.short)}. {esc(p.cover.museum)}</span></div>"""
    return css, body, "#1E2747"


# --------------------------------------------------------------------------- 15 Tabs
def tab_entries(p: PostData) -> list[tuple[str, str, bool]]:
    by_year: dict[int, list[Work]] = {}
    for w in p.all_works:
        if w.year:
            by_year.setdefault(w.year, []).append(w)
    ay = _absent_year(p)
    tabs = []
    for y in sorted(set(by_year) | ({ay} if ay else set())):
        if y == ay and y not in by_year:
            tabs.append((str(y), f"no {p.absent.get('label') or 'entry'}", True))
        else:
            names = by_year[y]
            text = label(p, names[0]) if len(names) == 1 else f"{label(p, names[0])}, +{len(names) - 1}"
            tabs.append((str(y), text, False))
    return tabs


def c15_tabs(p: PostData):
    tabs = tab_entries(p)[:7]
    colors = ["#C6D3C1", "#E7B9A4", "#BFCBE0", "#E2D39A", "#D7A2A2", "#C9C1E0", "#B9D9D2"]
    th = (1150 - 110 - 14 * (len(tabs) - 1)) / len(tabs)
    out, ci = [], 0
    for year, label, empty in tabs:
        if empty:
            out.append(f'<div class="tab" style="height:{th:.0f}px;border:3px dashed #EDE5D2;color:#EDE5D2"><span class="y">{year}</span><span class="l">{esc(label)}</span></div>')
        else:
            out.append(f'<div class="tab" style="height:{th:.0f}px;background:{colors[ci % len(colors)]}"><span class="y">{year}</span><span class="l">{esc(label)}</span></div>')
            ci += 1
    span = p.span()
    line = p.data.get("tabs_line") or (
        f"{_cap(numbers_to_words(len(tabs)))} tabs, {numbers_to_words(len(tabs))} stops between {span[0]} and {span[1]}."
        + (f" The one for {_absent_year(p)} is empty." if _absent_year(p) else ""))
    r = contain_bottom(p.cover, Rect(64, 760, 440, 518))
    css = f"""
.tabs{{left:880px;top:110px;width:172px;display:flex;flex-direction:column;gap:14px;font-family:{MONO};color:#221E16}}
.tab{{box-sizing:border-box;padding:0 0 0 40px;border-radius:0 20px 20px 0;display:flex;flex-direction:column;justify-content:center;gap:4px;overflow:hidden}}
.y{{font-weight:500;font-size:24px}} .l{{font-size:17px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:120px}}
.page{{left:0;top:0;width:900px;height:1350px;background:#E6D3A5}}
.hl{{left:64px;top:126px;width:772px;height:280px;font:800 84px/1 'Manrope';letter-spacing:-0.035em;color:#221E16;overflow:hidden}}
.line{{left:64px;top:430px;width:640px;font:500 26px/1.35 'Manrope';color:#4B4333}}
.cr{{left:{r.x + r.w + 28:.0f}px;bottom:72px;width:{max(160, 836 - r.x - r.w - 28):.0f}px;font:400 17px/1.45 {MONO};color:#4B4333}}
"""
    body = f"""<div class="abs tabs">{''.join(out)}</div>
<div class="abs page"></div>
<span class="abs" style="left:64px;top:72px;font:500 18px {MONO};letter-spacing:0.24em;color:#221E16">{BRAND}</span>
<h1 class="abs hl" data-fit data-min="44">{esc(p.headline)}</h1>
<p class="abs line">{esc(line)}</p>
{plate(p.cover, r)}
<span class="abs cr">{esc(_credit(p.cover))}<br>{esc(p.cover.museum)}</span>"""
    return css, body, "#2A2722"


BUILDERS = {
    "V01": c01_redacted, "V02": c02_slider, "V03": c03_contents, "V04": c04_accession, "V05": c05_year_dots,
    "V06": c06_tissue, "V07": c07_footnotes, "V08": c08_strips, "V09": c09_lookbook, "V10": c10_broadsheet,
    "V11": c11_age, "V12": c12_empty_frame, "V13": c13_notebook, "V14": c14_fan, "V15": c15_tabs,
}
