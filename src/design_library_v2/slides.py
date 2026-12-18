"""Fifteen V2 inner slides (owner review of the 30-design canvas, 2026-12-14).

Same contract as ``covers.py``. Inner slides keep the library rule that no viewer text is
smaller than 24 px (``editorial_slides.engine.MIN_FONT_PX``).
"""
from __future__ import annotations

from src.design_library_v2.covers import BRAND, _absent_year, _absent_date, _cap, _surname, label
from src.design_library_v2.model import PostData, Work, numbers_to_words, viewer_text
from src.design_library_v2.page import MONO, Rect, contain, contain_bottom, crop, esc, plate, point_in_crop
from src.design_library_v2.records import cm_text

FOOT = f"left:72px;right:72px;top:1262px;display:flex;justify-content:space-between;font:400 24px {MONO}"


def _work(p: PostData, cid: str | None, fallback: Work | None = None) -> Work:
    w = p.work(cid) if cid else None
    if w is None and fallback is None:
        raise KeyError(f"design data names unknown work {cid!r}")
    return w or fallback


def _foot(left: str, right: str, color: str, brand_color: str | None = None) -> str:
    return (f'<div class="abs" style="{FOOT};color:{color}"><span style="font-weight:500;letter-spacing:0.2em;'
            f'color:{brand_color or color}">{BRAND}</span><span>{esc(right) if right else ""}</span></div>'
            if not left else
            f'<div class="abs" style="{FOOT};color:{color}"><span>{esc(left)}</span><span style="font-weight:500;'
            f'letter-spacing:0.2em;color:{brand_color or color}">{BRAND}</span></div>')


# --------------------------------------------------------------------------- 16 Age bars
def age_rows(p: PostData) -> list[dict]:
    born, died = p.life
    rows = [{"name": label(p, w), "date": w.short_date, "work": w, "age": w.year - born} for w in p.all_works if w.year]
    ay = _absent_year(p)
    if ay:
        rows.append({"name": p.absent.get("label") or p.absent.get("title"), "date": f"{_absent_date(p)}, not shown",
                     "work": None, "age": ay - born})
        rows.sort(key=lambda r: r["age"])
    return rows[:9]


def s16_age_bars(p: PostData):
    born, died = p.life
    rows = age_rows(p)
    scale = 470 / max(1, died - born)
    ay = _absent_year(p)
    sur = _surname(p.artist) or p.artist
    if p.data.get("age_bars_line"):
        line = p.data["age_bars_line"]
    elif ay:
        later = sum(1 for r in rows if r["work"] is not None and r["age"] > ay - born)
        line = f"{_cap(numbers_to_words(later))} of the {numbers_to_words(sum(1 for r in rows if r['work']))} works come after {sur} turned {numbers_to_words(ay - born)}."
    else:
        line = f"From about {numbers_to_words(rows[0]['age'])} to about {numbers_to_words(rows[-1]['age'])}."
    rh = 92 if len(rows) <= 8 else 82
    out = []
    for r in rows:
        thumb = crop(r["work"], Rect(0, 0, 76, 76), style="position:relative;flex:none") if r["work"] else \
            '<div style="width:76px;height:76px;flex:none;border:2px dashed #C0392B"></div>'
        bar = (f'<div style="width:{r["age"] * scale:.0f}px;height:24px;background:#23303F"></div>' if r["work"] else
               f'<div style="width:{r["age"] * scale:.0f}px;height:24px;border:2px dashed #C0392B"></div>')
        out.append(f'<div class="row" style="height:{rh}px">{thumb}<div class="nm"><span class="t">{esc(r["name"])}</span>'
                   f'<span class="d">{esc(r["date"])}</span></div><div class="bar">{bar}<span class="a">about {r["age"]}</span></div></div>')
    mark = ""
    if ay:
        mark = f'<div class="abs" style="left:{72 + 76 + 18 + 250 + 18 + (ay - born) * scale:.0f}px;top:300px;width:2px;height:{len(rows) * (rh + 10):.0f}px;background:#C0392B;opacity:0.55"></div>'
    css = f"""
.hl{{left:72px;top:72px;width:936px;font:800 64px/1.02 'Figtree';letter-spacing:-0.03em;color:#1D2530}}
.sub{{left:72px;top:160px;width:936px;height:110px;font:400 28px/1.35 'Figtree';color:#4A5260;overflow:hidden}}
.rows{{left:72px;top:300px;width:936px;display:flex;flex-direction:column;gap:10px}}
.row{{display:flex;align-items:center;gap:18px}}
.nm{{width:250px;display:flex;flex-direction:column;gap:2px;overflow:hidden}}
.t{{font:600 25px/1.15 'Figtree';color:#1D2530;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.d{{font:400 24px {MONO};color:#5A6270;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.bar{{flex:1;display:flex;align-items:center;gap:12px}} .a{{font:500 24px {MONO};color:#1D2530;white-space:nowrap}}
"""
    body = f"""<h2 class="abs hl">How old was {esc(sur)}?</h2>
<p class="abs sub" data-fit data-min="24">{esc(line)}</p>
{mark}<div class="abs rows">{''.join(out)}</div>
{_foot(f'Ages from the life dates {born} to {died}', '', '#5A6270', '#1D2530')}"""
    return css, body, "#FAF9F5"


# --------------------------------------------------------------------------- 17 Route
def s17_route(p: PostData):
    rd = p.data["route"]
    stops = rd["stops"][:3]
    css = f"""
.hl{{left:72px;top:64px;width:936px;height:140px;font:600 64px/1.02 'Spectral';color:#2B2418;overflow:hidden}}
.sub{{left:72px;top:214px;width:936px;height:80px;font:italic 400 26px/1.35 'Spectral';color:#3F372B;overflow:hidden}}
.road{{top:330px;width:4px;height:870px;background:#2B2418}}
.dot{{left:182px;width:32px;height:32px;border-radius:50%;background:#B23A2C}}
.st{{display:flex;flex-direction:column;gap:6px;overflow:hidden}}
.nm{{font:600 36px/1.1 'Spectral';color:#2B2418}} .tx{{font:400 25px/1.35 'Spectral';color:#2B2418}}
"""
    out = []
    ys = [300, 600, 900][: len(stops)]
    for y, s in zip(ys, stops):
        w = _work(p, s.get("work"))
        r = contain(w, Rect(250, y, 260, 250))
        out.append(f'<div class="abs dot" style="top:{y + 110}px"></div>{plate(w, r)}'
                   f'<div class="abs st" style="left:{r.x + r.w + 36:.0f}px;top:{y + 40}px;width:{1008 - r.x - r.w - 36:.0f}px;height:220px">'
                   f'<span class="nm">{esc(s["name"])}</span><span class="tx">{esc(s["text"])}</span></div>')
    body = f"""<h2 class="abs hl" data-fit data-min="40">{esc(rd['title'])}</h2>
<p class="abs sub" data-fit data-min="24">{esc(rd.get('subtitle') or '')}</p>
<div class="abs road" style="left:188px"></div><div class="abs road" style="left:204px"></div>
{''.join(out)}
<div class="abs" style="left:182px;top:1190px;width:32px;height:32px;border-radius:50%;border:4px solid #2B2418;background:#EFE8D8"></div>
<span class="abs" style="left:240px;top:1190px;font:400 24px {MONO};color:#5C5141">{esc(rd.get('end_label') or '')}</span>
{_foot('', p.museums[0] if len(p.museums) == 1 else '', '#5C5141', '#2B2418')}"""
    return css, body, "#EFE8D8"


# --------------------------------------------------------------------------- 18 Stamps
def _stamp(w: Work, ring: str, x: float, y: float, rot: float, uid: str) -> str:
    return (f'<div class="abs" style="left:{x}px;top:{y}px;width:340px;height:340px;transform:rotate({rot}deg)">'
            f'<svg width="340" height="340" viewBox="0 0 340 340" aria-hidden="true" data-deco>'
            f'<circle cx="170" cy="170" r="164" fill="none" stroke="#B8322A" stroke-width="6"/>'
            f'<circle cx="170" cy="170" r="150" fill="none" stroke="#B8322A" stroke-width="2"/>'
            f'<path id="{uid}" d="M170,170 m-130,0 a130,130 0 1,1 260,0 a130,130 0 1,1 -260,0" fill="none"/>'
            f'<text font-family="IBM Plex Mono" font-weight="500" font-size="24" letter-spacing="4" fill="#B8322A">'
            f'<textPath href="#{uid}">{esc(ring.upper())}</textPath></text></svg>'
            f'{crop(w, Rect(65, 65, 210, 210), style="border-radius:50%")}</div>')


def s18_stamps(p: PostData):
    sd = p.data["stamps"]
    spots = [(110, 300, -7), (600, 480, 5), (190, 780, -2)]
    stamps = "".join(_stamp(_work(p, it.get("work")), it["ring"], x, y, rot, f"ring{i}")
                     for i, ((x, y, rot), it) in enumerate(zip(spots, sd["items"][:3])))
    css = """
.hl{left:72px;top:64px;width:936px;height:80px;font:400 66px/1.02 'DM Serif Text';color:#1F2A33;white-space:nowrap;overflow:hidden}
.sub{left:72px;top:156px;width:880px;height:80px;font:italic 400 28px/1.3 'DM Serif Text';color:#46525B;overflow:hidden}
.note{left:600px;top:880px;width:408px;height:330px;font:400 28px/1.3 'DM Serif Text';color:#1F2A33;overflow:hidden}
"""
    body = f"""<h2 class="abs hl" data-fitw data-max="66" data-min="40">{esc(sd['title'])}</h2>
<p class="abs sub" data-fit data-min="24">{esc(sd.get('subtitle') or '')}</p>
{stamps}
<p class="abs note" data-fit data-min="24">{esc(sd.get('note') or '')}</p>
{_foot('', p.museums[0] if len(p.museums) == 1 else '', '#46525B', '#1F2A33')}"""
    return css, body, "#DCE3E4"


# --------------------------------------------------------------------------- 19 Departures
def board_rows(p: PostData) -> list[tuple[str, str, bool]]:
    labels = p.data.get("board_labels") or {}
    rows = [(str(w.year), str(labels.get(w.cid) or w.short).upper(), False) for w in p.all_works if w.year]
    ay = _absent_year(p)
    if ay:
        rows.append((str(ay), str(p.absent.get("board") or p.absent.get("label") or "").upper(), True))
        rows.sort(key=lambda r: r[0])
    return rows[:9]


def s19_departures(p: PostData):
    rows = board_rows(p)

    def tiles(text: str, n: int, color: str) -> str:
        return "".join(f'<div class="flap" style="color:{color}">{esc(c) if c != " " else "&nbsp;"}</div>'
                       for c in text.ljust(n)[:n])
    body_rows = "".join(f'<div class="r"><div class="g">{tiles(y, 4, "#E2584A" if wave else "#F2B53A")}</div>'
                        f'<div class="g">{tiles(n, 14, "#E2584A" if wave else "#F2B53A")}</div></div>' for y, n, wave in rows)
    span = p.span()
    sur = _surname(p.artist)
    a = p.absent
    note = p.data.get("board_note") or (
        (f"{a.get('label') or a.get('title')}, {_absent_date(p)}, does not stop in this post. " if a else "")
        + (f"Everything else on the board runs from {span[0]} to {span[1]}." if span else ""))
    css = f"""
.top{{left:72px;right:72px;top:72px;display:flex;justify-content:space-between;align-items:baseline;color:#F2B53A}}
.cols{{left:72px;top:160px;display:flex;gap:24px;font:400 24px {MONO};color:#9C968A}}
.board{{left:72px;top:206px;display:flex;flex-direction:column;gap:14px;font-family:'JetBrains Mono'}}
.r{{display:flex;gap:24px}} .g{{display:flex;gap:4px}}
.flap{{width:40px;height:58px;display:flex;align-items:center;justify-content:center;background:linear-gradient(#232323 0 49%,#050505 49% 51%,#1B1B1B 51%);border-radius:4px;font-weight:700;font-size:34px}}
.note{{left:72px;top:{206 + len(rows) * 72 + 30}px;width:900px;height:{1230 - 206 - len(rows) * 72 - 30}px;font:400 26px/1.45 'JetBrains Mono';color:#E9E3D3;overflow:hidden}}
"""
    body = f"""<div class="abs top"><h2 style="font:700 44px 'JetBrains Mono'">Departures</h2><span style="font:400 24px 'JetBrains Mono';color:#C9C2B2">{esc(sur + ' line, ' if sur else '')}{span[0]} to {span[1]}</span></div>
<div class="abs cols"><span style="width:172px">Year</span><span>Work</span></div>
<div class="abs board">{body_rows}</div>
<p class="abs note" data-fit data-min="24">{esc(note)}</p>
{_foot('', p.museums[0] if len(p.museums) == 1 else '', '#9C968A', '#F2B53A')}"""
    return css, body, "#0E0E0E"


# --------------------------------------------------------------------------- 20 Playbill
def s20_playbill(p: PostData):
    pb = p.data["playbill"]
    w = _work(p, pb.get("work"))
    r = contain(w, Rect(310, 330, 460, 640))
    css = """
.f1{left:28px;top:28px;width:1024px;height:1294px;border:6px solid #1C1512}
.f2{left:44px;top:44px;width:992px;height:1262px;border:2px solid #A1231B}
.ser{left:72px;right:72px;top:84px;text-align:center;font:400 24px 'Libre Baskerville';letter-spacing:0.28em;text-transform:uppercase;color:#1C1512}
.ttl{left:72px;right:72px;top:130px;height:110px;text-align:center;font:400 94px/1.1 'Alfa Slab One';color:#A1231B;white-space:nowrap;overflow:hidden}
.tag{left:72px;right:72px;top:252px;text-align:center;font:italic 400 30px 'Libre Baskerville';color:#1C1512}
.story{left:130px;right:130px;top:1000px;height:200px;text-align:center;font:400 26px/1.5 'Libre Baskerville';color:#1C1512;overflow:hidden}
"""
    body = f"""<div class="abs f1"></div><div class="abs f2"></div>
<span class="abs ser">{esc(pb.get('series') or '')}</span>
<h2 class="abs ttl" data-fitw data-max="94" data-min="48">{esc(pb['title'])}</h2>
<span class="abs tag">{esc(pb.get('tagline') or '')}</span>
{plate(w, r, style='border:2px solid #1C1512')}
<p class="abs story" data-fit data-min="24">{esc(pb['story'])}</p>
<div class="abs" style="left:72px;right:72px;top:1240px;display:flex;justify-content:space-between;font:400 24px 'Libre Baskerville';color:#1C1512">
<span style="font-weight:700;letter-spacing:0.2em">{BRAND}</span><span>{esc(w.artist)}, {esc(w.short_date)}</span></div>"""
    return css, body, "#EEE2C6"


# --------------------------------------------------------------------------- 21 Specimen
def s21_specimen(p: PostData):
    sp = p.data["specimen"]
    w = _work(p, sp.get("work"))
    focus = tuple(sp["focus"])
    zoom = float(sp.get("zoom", 2.0))
    box = Rect(240, 150, 600, 450)
    px, py = point_in_crop(w, box, focus, zoom, focus)
    f = w.facts
    lines = [f"<b>{esc(sp['name'])}</b>", f"<i>{esc(sp.get('sub') or '')}</i>", esc(w.artist), esc(w.short_date)]
    if f.medium:
        lines.append(esc(viewer_text(f.medium.split(";")[0])))
    if w.dims:
        lines.append(esc(w.dims))
    lines.append(esc(f"{w.museum}{', ' + f.accession if f.accession else ''}"))
    rb = contain(w, Rect(668, 690, 340, 240))
    css = """
.frame{left:36px;top:36px;width:1008px;height:1278px;background:#F3EFE4}
.cap{left:108px;top:92px;font:400 24px 'Courier Prime';color:#2A2118}
.label{left:100px;top:670px;width:540px;padding:24px 28px;background:#FFFDF6;border:1.5px solid #2A2118;transform:rotate(-1.2deg);display:flex;flex-direction:column;gap:4px;font:400 24px/1.3 'Courier Prime';color:#2A2118}
.note{left:108px;top:1040px;width:864px;height:180px;font:400 44px/1.15 'Crimson Pro';color:#2A2118;overflow:hidden}
"""
    body = f"""<div class="abs frame"></div>
<span class="abs cap">{esc(sp.get('caption') or 'Fig. A detail, enlarged')}</span>
{crop(w, box, focus=focus, zoom=zoom, style='border:2px solid #2A2118')}
<svg class="abs" style="left:0;top:0" width="1080" height="1350" aria-hidden="true"><line x1="{px + 6:.0f}" y1="{py - 130:.0f}" x2="{px:.0f}" y2="{py:.0f}" stroke="#4A4A4A" stroke-width="4" stroke-linecap="round"/><circle cx="{px + 6:.0f}" cy="{py - 134:.0f}" r="14" fill="#B8322A"/></svg>
<div class="abs label">{''.join(f'<span>{l}</span>' for l in lines)}</div>
{plate(w, Rect(rb.x, 690, rb.w, rb.h))}
<span class="abs" style="left:{rb.x:.0f}px;top:{690 + rb.h + 10:.0f}px;width:340px;font:400 24px 'Courier Prime';color:#2A2118">The whole work.</span>
<p class="abs note" data-fit data-min="28">{esc(sp.get('note') or '')}</p>
<span class="abs" style="left:108px;top:1250px;font:700 24px 'Courier Prime';letter-spacing:0.2em;color:#2A2118">{BRAND}</span>"""
    return css, body, "#3B2A1E"


# --------------------------------------------------------------------------- 22 Find
def s22_find(p: PostData):
    fd = p.data["find"]
    w = _work(p, fd.get("work"))
    focus = (float(fd.get("focus_x", 0.5)), 0.5)
    css = f"""
.band{{left:0;top:1090px;width:1080px;height:260px;padding:40px 72px;display:flex;flex-direction:column;gap:12px;color:#F3EEDF}}
.q{{font:800 60px/1 'Hanken Grotesk';letter-spacing:-0.03em;white-space:nowrap;overflow:hidden}}
.m{{display:flex;justify-content:space-between;font:400 24px {MONO};color:#C9C4B3}}
"""
    body = f"""{crop(w, Rect(0, 0, 1080, 1090), focus=focus)}
<div class="abs band"><h2 class="q" data-fitw data-max="60" data-min="36">{esc(fd['question'])}</h2>
<div class="m"><span>{esc(fd.get('hint') or 'Answer on the next slide')}</span><span>{esc(w.artist)}, {esc(w.short_date)}</span></div>
<span style="font:500 24px {MONO};letter-spacing:0.2em">{BRAND}</span></div>"""
    return css, body, "#1E2B22"


# --------------------------------------------------------------------------- 23 Lights out
def s23_lights_out(p: PostData):
    sd = p.data["spotlight"]
    w = _work(p, sd.get("work"))
    pt = tuple(sd["point"])
    box = Rect(0, 0, 1080, 1350)
    cx, cy = point_in_crop(w, box, w.focal, 1.0, pt)
    beam = int(sd.get("beam", 170))
    css = """
.txt{left:72px;top:880px;width:936px;display:flex;flex-direction:column;gap:18px;color:#EDE6D6}
.t{font:italic 400 96px/1 'Fraunces'} .x{font:400 32px/1.3 'Fraunces';max-width:860px;max-height:180px;overflow:hidden}
"""
    body = f"""{crop(w, box)}
<div class="abs" style="left:0;top:0;width:1080px;height:1350px;background:radial-gradient(circle at {cx:.0f}px {cy:.0f}px, rgba(5,5,7,0) 0, rgba(5,5,7,0) {beam}px, rgba(5,5,7,0.94) {beam + 110}px)"></div>
<div class="abs txt"><h2 class="t">{esc(sd.get('title') or 'Lights out.')}</h2><p class="x" data-fit data-min="26">{esc(sd['text'])}</p></div>
{_foot('', f'{w.credit}', '#B9B2A2', '#EDE6D6')}"""
    return css, body, "#050507"


# --------------------------------------------------------------------------- 24 Panels
def s24_panels(p: PostData):
    pd = p.data["panels"]
    w = _work(p, pd.get("work"))
    boxes = [Rect(72, 150, 936, 400), Rect(72, 570, 458, 560), Rect(550, 570, 458, 560)]
    out = []
    for i, (box, it) in enumerate(zip(boxes, pd["items"][:3])):
        pos = "left:16px;top:16px" if i == 0 else "left:16px;bottom:16px"
        cap = f'<span class="cp" style="{pos}">{esc(it["caption"])}</span>'
        out.append(crop(w, box, focus=tuple(it["focus"]), zoom=float(it.get("zoom", 1.5)), cls="pn", inner=cap))
    css = """
.hl{left:72px;top:64px;font:800 52px/1 'Rubik';letter-spacing:-0.02em;color:#141414;white-space:nowrap}
.pn{border:5px solid #141414;background:#222}
.cp{position:absolute;max-width:420px;padding:10px 16px;background:#F7E27A;border:3px solid #141414;font:700 28px/1.2 'Comic Neue';color:#141414}
.note{left:72px;top:1150px;width:936px;height:90px;font:600 24px/1.4 'Rubik';color:#141414;overflow:hidden}
"""
    body = f"""<h2 class="abs hl" data-fitw data-max="52" data-min="32">{esc(pd.get('title') or 'In three panels')}</h2>
{''.join(out)}
<p class="abs note" data-fit data-min="24">{esc(pd.get('note') or f'All three come from one work: {w.credit}.')}</p>
{_foot('', w.museum, '#4A4740', '#141414')}"""
    return css, body, "#F4F1EA"


# --------------------------------------------------------------------------- 25 Dictionary
def s25_dictionary(p: PostData):
    g = p.data["glossary"]
    w = _work(p, g.get("work"))
    r = contain_bottom(w, Rect(80, 760, 600, 518))
    lines = [f"{w.credit}"] + ([w.dims] if w.dims else []) + [w.museum]
    css = f"""
.lab{{left:80px;top:88px;font:400 24px {MONO};color:#6A655C}}
.term{{left:80px;top:130px;width:920px;height:170px;font:700 150px/1 'Gelasio';letter-spacing:-0.02em;color:#1D1B18;white-space:nowrap;overflow:hidden}}
.pos{{left:80px;top:310px;font:italic 400 32px 'Gelasio';color:#6A655C}}
.def{{left:80px;top:370px;width:900px;height:130px;font:400 46px/1.2 'Gelasio';color:#1D1B18;overflow:hidden}}
.ex{{left:80px;top:520px;width:880px;height:210px;font:italic 400 28px/1.4 'Gelasio';color:#3E3A33;overflow:hidden}}
.cr{{left:{r.x + r.w + 28:.0f}px;bottom:72px;width:{1000 - r.x - r.w - 28:.0f}px;display:flex;flex-direction:column;gap:8px;font:400 24px/1.35 {MONO};color:#4F4A42}}
"""
    body = f"""<span class="abs lab">Artfolio glossary</span>
<h2 class="abs term" data-fitw data-max="150" data-min="72">{esc(g.get('syllables') or g['term'])}</h2>
<span class="abs pos">{esc(g.get('pos') or 'noun')}</span>
<p class="abs def" data-fit data-min="30"><span style="font-weight:700;color:#B8322A">1.</span> {esc(g['definition'])}</p>
<p class="abs ex" data-fit data-min="24">{esc(g.get('note') or '')}</p>
{plate(w, r)}
<div class="abs cr">{''.join(f'<span>{esc(l)}</span>' for l in lines)}<span style="margin-top:14px;font-weight:500;letter-spacing:0.2em;color:#1D1B18">{BRAND}</span></div>"""
    return css, body, "#FFFFFF"


# --------------------------------------------------------------------------- 26 Turn your phone
def turn_work(p: PostData) -> Work | None:
    td = p.data.get("turn") or {}
    if td.get("work"):
        return p.work(td["work"])
    wide = [w for w in p.works if w.aspect >= 1.3]
    return max(wide, key=lambda w: w.aspect) if wide else None


def s26_turn(p: PostData):
    w = turn_work(p)
    td = p.data.get("turn") or {}
    text = td.get("text") or f"{w.credit}."
    long_side, short_side = 1150, 780
    if w.aspect > long_side / short_side:
        iw, ih = long_side, long_side / w.aspect
    else:
        ih, iw = short_side, short_side * w.aspect
    css = f"""
.cue{{left:72px;top:30px;height:56px;display:flex;align-items:center;gap:16px;font:600 26px 'Sora';color:#E9EEF0}}
.cap{{left:-495px;top:620px;width:1150px;height:110px;transform:rotate(90deg);display:flex;flex-direction:column;justify-content:center;gap:6px;color:#E9EEF0}}
"""
    body = f"""<div class="abs cue"><svg width="44" height="44" viewBox="0 0 44 44" aria-hidden="true"><rect x="13" y="6" width="18" height="30" rx="3" fill="none" stroke="#E9EEF0" stroke-width="2.5"/><path d="M36 30 A16 16 0 0 0 30 10 M30 10 L36 11 M30 10 L31 16" fill="none" stroke="#E9EEF0" stroke-width="2.5" stroke-linecap="round"/></svg><span>{esc(td.get('cue') or 'Turn your phone for this one')}</span></div>
<img class="art" src="{esc(w.uri)}" alt="{esc(w.short)}, turned sideways" style="left:{540 - iw / 2:.0f}px;top:{675 - ih / 2:.0f}px;width:{iw:.0f}px;height:{ih:.0f}px;transform:rotate(90deg)">
<div class="abs cap"><span style="font:400 30px/1.2 'Sora'">{esc(text)}</span><span style="font:400 24px {MONO};color:#B9C4C9">{esc(w.artist)}, {esc(w.short_date)}. {esc(w.museum)}</span></div>
<span class="abs" style="left:72px;top:1282px;font:500 24px {MONO};letter-spacing:0.2em;color:#E9EEF0">{BRAND}</span>"""
    return css, body, "#1D3440"


# --------------------------------------------------------------------------- 27 Pins
def s27_pins(p: PostData):
    pd = p.data["pins"]
    w = _work(p, pd.get("work"))
    r = contain(w, Rect(72, 180, 936, 640))
    pins = "".join(f'<div class="pin" style="left:{r.x + pt["x"] * r.w - 24:.0f}px;top:{r.y + pt["y"] * r.h - 24:.0f}px">{i}</div>'
                   for i, pt in enumerate(pd["points"][:6], start=1))
    legend = "".join(f'<div class="lg"><span class="dot">{i}</span><span>{esc(pt["label"])}</span></div>'
                     for i, pt in enumerate(pd["points"][:6], start=1))
    css = """
.hl{left:72px;top:72px;font:800 58px/1 'Outfit';letter-spacing:-0.02em;color:#16202A;white-space:nowrap}
.pin{position:absolute;width:48px;height:48px;border-radius:50%;border:3px solid #fff;background:#C2402F;color:#fff;display:flex;align-items:center;justify-content:center;font:800 24px 'Outfit'}
.legend{left:72px;width:936px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:40px;row-gap:22px;font:400 26px/1.3 'Outfit';color:#16202A}
.lg{display:flex;gap:16px;align-items:flex-start}
.dot{width:40px;height:40px;flex:none;border-radius:50%;background:#C2402F;color:#fff;display:flex;align-items:center;justify-content:center;font:800 24px 'Outfit'}
"""
    body = f"""<h2 class="abs hl" data-fitw data-max="58" data-min="36">{esc(pd.get('title') or 'Things to look for')}</h2>
{plate(w, r)}{pins}
<div class="abs legend" style="top:{r.y + r.h + 40:.0f}px">{legend}</div>
{_foot('', f'{w.credit}', '#4C5660', '#16202A')}"""
    return css, body, "#EDF0EE"


# --------------------------------------------------------------------------- 28 Two works
def s28_compare(p: PostData):
    cd = p.data["compare"]
    a, b = _work(p, cd["a"]), _work(p, cd["b"])
    ra = contain(a, Rect(72, 210, 420, 600))
    rb = contain(b, Rect(532, 520, 476, 380))
    css = """
.hl{left:72px;top:64px;width:936px;font:400 88px/1 'Rozha One';color:#1B2230;white-space:nowrap}
.n{left:532px;top:200px;display:flex;flex-direction:column;gap:4px;color:#2F57A8}
.cap{font:400 25px/1.4 'Karla';color:#1B2230;overflow:hidden}
.note{left:72px;top:1080px;width:936px;height:150px;font:400 40px/1.2 'Rozha One';color:#1B2230;overflow:hidden}
"""
    body = f"""<h2 class="abs hl" data-fitw data-max="88" data-min="48">{esc(cd['title'])}</h2>
{plate(a, ra)}
<div class="abs n"><span style="font:400 250px/0.9 'Rozha One'">{esc(cd['number'])}</span><span style="font:italic 400 28px 'Karla';color:#1B2230">{esc(cd.get('unit') or '')}</span></div>
{plate(b, rb)}
<p class="abs cap" style="left:{ra.x:.0f}px;top:{ra.y + ra.h + 20:.0f}px;width:{max(420, ra.w):.0f}px;height:120px"><b>{esc(a.credit)}.</b> {esc(cd.get('a_text') or '')}</p>
<p class="abs cap" style="left:532px;top:{rb.y + rb.h + 20:.0f}px;width:476px;height:120px"><b>{esc(b.credit)}.</b> {esc(cd.get('b_text') or '')}</p>
<p class="abs note" data-fit data-min="28">{esc(cd.get('note') or '')}</p>
{_foot('', p.museums[0] if len(p.museums) == 1 else '', '#4E5664', '#1B2230')}"""
    return css, body, "#E9ECEF"


# --------------------------------------------------------------------------- 29 Overlay
def overlay_work(p: PostData) -> Work | None:
    od = p.data.get("overlay") or {}
    return p.work(od.get("work")) if od.get("work") else None


def s29_overlay(p: PostData):
    a = p.absent
    w = overlay_work(p)
    od = p.data.get("overlay") or {}
    ah, aw = float(a["height_cm"]), float(a["width_cm"])
    wh, ww = w.facts.height_cm, w.facts.width_cm
    s = min(936 / max(aw, ww), 640 / max(ah, wh))
    label = a.get("label") or a.get("title")
    ratio = (aw * ah) / (ww * wh)
    title = od.get("title") or (f"Almost the same size as {label}" if 0.85 <= ratio <= 1.15 else f"{w.short} beside {label}")
    sub = od.get("sub") or f"Drawn at the same scale from the museum's dimensions. {label} is only an outline."
    css = f"""
.hl{{left:72px;top:72px;width:936px;height:140px;font:700 62px/1.05 'Bitter';letter-spacing:-0.015em;color:#1A1E22;overflow:hidden}}
.sub{{left:72px;top:222px;width:936px;height:90px;font:italic 400 28px/1.35 'Bitter';color:#474D54;overflow:hidden}}
.leg{{left:72px;top:{330 + max(ah, wh) * s + 36:.0f}px;width:936px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:40px;font:400 24px/1.45 {MONO}}}
"""
    body = f"""<h2 class="abs hl" data-fit data-min="40">{esc(title)}</h2>
<p class="abs sub" data-fit data-min="24">{esc(sub)}</p>
{plate(w, Rect(72, 330, ww * s, wh * s))}
<div class="abs" style="left:72px;top:330px;width:{aw * s:.0f}px;height:{ah * s:.0f}px;border:4px dashed #B23A2C"></div>
<div class="abs leg"><div style="display:flex;flex-direction:column"><span>{esc(w.short)}</span><span>{esc(w.short_date)}</span><span style="font-weight:500">{esc(w.dims)}</span></div>
<div style="display:flex;flex-direction:column;color:#B23A2C"><span>{esc(label)}</span><span>{esc(_absent_date(p))}, not shown</span><span style="font-weight:500">{esc(cm_text(ah, aw))}</span></div></div>
{_foot('', 'Dimensions: museum records', '#474D54', '#1A1E22')}"""
    return css, body, "#F4F2EC"


# --------------------------------------------------------------------------- 30 Colophon
def s30_colophon(p: PostData):
    works = [p.cover, *p.works]
    span = p.span()
    n = len(works)
    who = f" by {p.artist}" if p.artist else ""
    when = "" if not span else (f", from {span[0]}" if span[0] == span[1] else f", from {span[0]} to {span[1]}")
    first = f"This post brings together {numbers_to_words(n)} works{who}{when}."

    def the(name: str) -> str:
        return "the " + name[4:] if name.lower().startswith("the ") else "the " + name

    museums = p.museums
    where = (f"All {numbers_to_words(n)} belong to {the(museums[0])}, which shares them" if len(museums) == 1
             else f"They belong to {', '.join(the(m) for m in museums[:-1])} and {the(museums[-1])}, which share them")
    a = p.absent
    second = a.get("colophon") if a else None
    acc = [w.facts.accession for w in sorted(works, key=lambda w: (w.year or 9999))]
    # one element per number: the QA contrast probe measures each text box, and a wrapped
    # line's box is mostly empty paper
    acc_line = '<span data-deco> · </span>'.join(f"<span>{esc(a)}</span>" for a in acc) if all(acc) else ""
    thumbs = "".join(crop(w, Rect(0, 0, 72, 72), style="position:relative;flex:none") for w in p.all_works[:10])
    css = f"""
.wrap{{left:140px;right:140px;top:130px;bottom:96px;display:flex;flex-direction:column;align-items:center;gap:28px;text-align:center;color:#2A241C}}
.p1{{font:400 34px/1.45 'Sorts Mill Goudy'}} .p2{{font:italic 400 34px/1.45 'Sorts Mill Goudy'}}
.p3{{font:400 26px/1.5 'Sorts Mill Goudy';color:#463E33}}
.acc{{font:500 24px/1.6 {MONO};color:#2F2A22}}
"""
    body = f"""<div class="abs wrap" data-fit data-min="24">
<span style="font:400 26px 'Sorts Mill Goudy';letter-spacing:0.4em">COLOPHON</span>
<p class="p1">{esc(first)}</p>{f'<p class="p2">{esc(second)}</p>' if second else ''}
<p class="p3">{esc(where)} as open access images.</p>
<div style="display:flex;gap:12px">{thumbs}</div>
{f'<p class="acc">{acc_line}</p>' if acc_line else ''}
<div style="margin-top:auto;display:flex;flex-direction:column;align-items:center;gap:8px"><span style="font:500 24px {MONO};letter-spacing:0.3em">{BRAND}</span><span style="font:italic 400 26px 'Sorts Mill Goudy'">{esc(p.handle)}</span></div></div>"""
    return css, body, "#F6F2E8"


BUILDERS = {
    "V16": s16_age_bars, "V17": s17_route, "V18": s18_stamps, "V19": s19_departures, "V20": s20_playbill,
    "V21": s21_specimen, "V22": s22_find, "V23": s23_lights_out, "V24": s24_panels, "V25": s25_dictionary,
    "V26": s26_turn, "V27": s27_pins, "V28": s28_compare, "V29": s29_overlay, "V30": s30_colophon,
}
