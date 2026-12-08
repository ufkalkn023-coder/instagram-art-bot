"""Family B: contemporary experimental editorial slides (owner kept all but B07)."""
from __future__ import annotations

import colorsys

from src.editorial_slides.analysis import (
    analyze,
    busy_edge,
    contrast,
    crop_file,
    fit_box,
    hexc,
    ink_on,
    mix,
    pick_detail,
)
from src.editorial_slides.engine import H, W, SlideContext, art, esc
from src.editorial_slides.work import SlideWork

BONE = (240, 235, 225)
INK = (17, 17, 19)
COBALT = (25, 69, 224)
VERMILION = (196, 37, 28)
ACID = (201, 232, 43)


def theme(ctx: SlideContext, **d) -> dict:
    t = dict(ground=hexc(BONE), ink=hexc(INK), muted="#45423d", accent=hexc(COBALT))
    t.update(d)
    t.update(ctx.theme or {})
    return t


def field_colour(an: dict):
    """A strong editorial field: the artwork accent pushed towards full saturation, else vermilion."""
    base = an["accent"]
    if not base:
        return VERMILION
    h, light, s = colorsys.rgb_to_hls(*(c / 255 for c in base))
    r, g, b = colorsys.hls_to_rgb(h, min(0.42, max(0.28, light)), min(1, s * 1.35 + 0.15))
    return (r * 255, g * 255, b * 255)


def b01_knockout(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 820, 830)
    x = W - 60 - w
    edge = busy_edge(work.path)
    word = esc(c.surname.upper())
    if edge == "top":
        y, ty = 330, 330 - 205
    else:
        y = 140
        ty = y + h - 115
    # clip-path coordinates are local to the duplicated word layer
    cx, cy = x - 56, y - ty
    clip = f"polygon({cx:.1f}px {cy:.1f}px,{cx + w:.1f}px {cy:.1f}px,{cx + w:.1f}px {cy + h:.1f}px,{cx:.1f}px {cy + h:.1f}px)"
    css = f"""
    .wd{{left:56px;right:40px;top:{ty:.0f}px;height:320px;font:400 300px/1 'Anton';letter-spacing:-.01em;white-space:nowrap;color:{t['ink']}}}
    .ko{{color:{t['ground']};clip-path:{clip};z-index:3}}
    img.art{{z-index:2}}
    .cap{{left:60px;bottom:64px;width:{min(560, W - 140):.0f}px;color:{t['ink']};z-index:4}}
    .ti{{font:italic 400 44px/1.08 'InstrumentSerifItalic';max-height:150px;overflow:hidden}}
    .cr{{font:500 24px 'PlexMono';margin-top:14px;letter-spacing:.02em}}
    """
    if edge == "bottom" and y + h > H - 64 - 220 - 20:
        css += f".cap{{bottom:auto;top:{y + h + 150:.0f}px}}"
    body = f"""<div class="abs wd" data-deco><span data-fitw data-max="320" data-min="140">{word}</span></div>
    {art(work.path, x, y, w, h)}<div class="abs wd ko" data-deco><span data-fitw data-max="320" data-min="140">{word}</span></div>
    <div class="abs cap"><div class="ti bal" data-fit data-min="30">{esc(c.title)}</div><div class="cr">{esc(c.artist)} / {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def b02_year(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    t = theme(ctx, accent=hexc(field_colour(an)) if an["accent"] else hexc(COBALT))
    w, h = fit_box(an["aspect"], 900, 820)
    x = (W - w) / 2
    y = max(H - 80 - h, 440)
    css = f"""
    .yr{{left:30px;right:30px;top:180px;font:400 440px/.9 'Anton';color:{t['accent']};text-align:center;letter-spacing:-.02em}}
    img.art{{z-index:2}}
    .tl{{left:60px;top:56px;width:640px;color:{t['ink']};z-index:3}}
    .tl .a{{font:500 24px 'PlexMono';letter-spacing:.06em}}
    .tl .b{{font:400 40px/1.1 'SpaceGrotesk';font-weight:500;margin-top:8px}}
    .rt{{right:60px;top:60px;font:500 24px 'PlexMono';color:{t['ink']};z-index:3}}
    """
    body = f"""<div class="abs yr" data-deco><span data-fitw data-max="440" data-min="200">{esc(c.year or c.date)}</span></div>{art(work.path, x, y, w, h)}
    <div class="abs tl"><div class="a">{esc(c.artist)}</div><div class="b bal" data-fit data-min="28" style="max-height:100px">{esc(c.title)}</div></div><div class="abs rt">{esc(c.date)}</div>"""
    return css, body, t["ground"]


def b03_swiss(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, accent=hexc(VERMILION))
    an = analyze(work.path)
    c = work.credits
    m, g = 60, 20
    colw = (W - 2 * m - 5 * g) / 6

    def gx(i):
        return m + i * (colw + g)

    if an["aspect"] <= 1.0:
        w, h = fit_box(an["aspect"], gx(6) - g - gx(2), H - 2 * m - 120)
        x, y = gx(2), m + 120
        data = f"left:{m}px;top:{m + 120}px;width:{2 * colw + g:.0f}px"
        data_h = H - 2 * m - 300
    else:
        y = m + 100 + 360
        w, h = fit_box(an["aspect"], W - 2 * m, H - y - m - 150)
        x = m
        data = f"left:{m}px;top:{m + 100}px;width:{W - 2 * m:.0f}px;display:grid;grid-template-columns:1fr 1fr;column-gap:{g}px"
        data_h = y - m - 120
    rows = [("Title", c.title), ("Artist", c.artist), ("Date", c.date), ("Collection", c.museum)]
    rows_html = "".join(f'<div class="rw"><div class="lb">{k}</div><div class="vl">{esc(v)}</div></div>' for k, v in rows if v)
    css = f"""
    .sq{{left:{m}px;top:{m}px;width:56px;height:56px;background:{t['accent']}}}
    .hd{{left:{gx(2):.0f}px;top:{m + 8}px;font:500 24px 'PlexMono';color:{t['ink']};letter-spacing:.04em}}
    .dt{{{data};color:{t['ink']}}}
    .rw{{border-top:2px solid {t['ink']};padding:10px 0 22px}}
    .lb{{font:500 24px 'PlexMono';color:{t['accent']}}}
    .vl{{font:400 30px/1.18 'SpaceGrotesk';margin-top:6px;overflow-wrap:break-word}}
    .ix{{left:{m}px;bottom:{m - 16}px;font:400 150px/1 'ArchivoBlack';color:{t['ink']}}}
    """
    body = f"""<div class="abs sq"></div><div class="abs hd">{ctx.head('Artfolio')}</div><div class="abs dt" data-fit data-min="24" style="max-height:{data_h:.0f}px;font-size:30px">{rows_html}</div>
    {art(work.path, x, y, w, h)}<div class="abs ix" data-deco>{ctx.number}</div>"""
    return css, body, t["ground"]


def b04_spine(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    strip = field_colour(an)
    t = theme(ctx, strip=hexc(strip))
    sw = 250
    w, h = fit_box(an["aspect"], W - sw - 120, H - 300)
    x, y = sw + (W - sw - w) / 2, 90
    css = f"""
    .st{{left:0;top:0;width:{sw}px;height:{H}px;background:{t['strip']}}}
    .sp{{left:{(sw - 210) / 2:.0f}px;top:{H - 60}px;width:{H - 120}px;height:220px;transform-origin:0 0;transform:rotate(-90deg);font:400 210px/1 'Anton';color:{ink_on(strip)};white-space:nowrap;overflow:hidden}}
    .cp{{left:{x:.0f}px;top:{y + h + 40:.0f}px;width:{max(w, 600):.0f}px;color:{t['ink']}}}
    .cp .a{{font:400 34px/1.15 'SpaceGrotesk';font-weight:500}}
    .cp .b{{font:500 24px 'PlexMono';margin-top:10px}}
    """
    body = f"""<div class="abs st"></div><div class="abs sp" data-deco><span data-fitw data-max="230" data-min="80">{esc(c.surname.upper())}</span></div>
    {art(work.path, x, y, w, h)}<div class="abs cp"><div class="a bal" data-fit data-min="26" style="max-height:130px">{esc(c.title)}</div><div class="b">{esc(c.artist)} / {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def b05_aperture(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    f = field_colour(an)
    while max(contrast(f, (244, 239, 230)), contrast(f, INK)) < 5.5:
        f = mix(f, (10, 10, 12), 0.12)
    t = theme(ctx, ground=hexc(f))
    ink = ink_on(f)
    w, h = fit_box(an["aspect"], 760, 900)
    x, y = W - 70 - w, 70
    css = f"""
    .tx{{left:70px;bottom:70px;width:{min(880, W - 140)}px;color:{ink}}}
    .ti{{font:700 64px/1.02 'Syne';letter-spacing:-.01em;max-height:{max(200, H - y - h - 200):.0f}px;overflow:hidden}}
    .cr{{font:500 26px 'PlexMono';margin-top:18px}}
    .nb{{left:70px;top:70px;font:500 26px 'PlexMono';color:{ink}}}
    """
    body = f"""<div class="abs nb">{ctx.number}</div>{art(work.path, x, y, w, h)}<div class="abs tx"><div class="ti bal" data-fit data-min="34">{esc(c.title)}</div><div class="cr">{esc(c.artist)}, {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def b06_contact(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#111113", ink="#efe9df", muted="#b6ae9f")
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 960, 700)
    x, y = (W - w) / 2, 80 + (700 - h) / 2
    tiles = ""
    for i in range(3):
        box = pick_detail(work.path, frac=0.2, rank=i, aspect=1.0).box
        p = crop_file(work.path, box, ctx.cache_dir, 700)
        tx = 60 + i * 330
        tiles += art(p, tx, 850, 300, 300, style="object-fit:cover") + f'<div class="abs fn" style="left:{tx}px;top:1160px">{i + 1:02d}</div>'
    css = f"""
    .fn{{font:500 24px 'PlexMono';color:{t['muted']}}}
    .cp{{left:60px;right:60px;top:1200px;bottom:30px;color:{t['ink']};display:flex;justify-content:space-between;gap:30px;align-items:baseline}}
    .cp .a{{font:400 34px/1.1 'SpaceGrotesk';font-weight:500;max-width:640px;max-height:110px}}
    .cp .b{{font:500 24px/1.2 'PlexMono';color:{t['muted']};text-align:right;max-width:330px}}
    """
    body = f"""{art(work.path, x, y, w, h)}{tiles}<div class="abs cp"><div class="a" data-fit data-min="24">{esc(c.title)}</div><div class="b">{esc(c.artist)}<br>{esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def b08_brutal(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, accent=hexc(ACID))
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], W, 780)
    x = (W - w) / 2
    y = 0 if an["aspect"] >= W / 780 else 60
    top = y + h + 40
    css = f"""
    .ti{{left:56px;right:56px;top:{top:.0f}px;height:{H - top - 150:.0f}px;font:400 104px/.92 'ArchivoBlack';text-transform:uppercase;color:{t['ink']};letter-spacing:-.02em;overflow:hidden}}
    .bar{{left:56px;bottom:66px;width:20px;height:44px;background:{t['accent']}}}
    .cr{{left:96px;bottom:70px;right:56px;font:500 26px 'PlexMono';color:{t['ink']};display:flex;justify-content:space-between}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs ti" data-fit data-min="44">{esc(c.title)}</div><div class="abs bar"></div><div class="abs cr"><span>{esc(c.artist)}</span><span>{esc(c.date)}</span></div>"""
    return css, body, t["ground"]


def b09_echo(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    half = W / 2
    w, h = fit_box(an["aspect"], half - 90, H - 380)
    x = (half - w) / 2 + 10
    y = 120 + (H - 380 - h) / 2
    p = crop_file(work.path, pick_detail(work.path, frac=0.3, aspect=half / H).box, ctx.cache_dir)
    css = f"""
    .hl{{left:{half}px;top:0;width:2px;height:{H}px;background:{t['ink']};z-index:3}}
    .tg{{left:{half + 24}px;top:28px;padding:6px 12px;background:{t['ground']};font:500 24px 'PlexMono';color:{t['ink']};z-index:3}}
    .cp{{left:{x:.0f}px;top:{y + h + 40:.0f}px;width:{half - 90:.0f}px;color:{t['ink']}}}
    .cp .a{{font:italic 400 40px/1.1 'InstrumentSerifItalic';max-height:180px;overflow:hidden}}
    .cp .b{{font:400 26px/1.35 'Hanken';margin-top:12px}}
    """
    body = f"""{art(work.path, x, y, w, h)}{art(p, half, 0, half, H, style='object-fit:cover')}
    <div class="abs hl"></div><div class="abs tg">DETAIL</div>
    <div class="abs cp"><div class="a bal" data-fit data-min="28">{esc(c.title)}</div><div class="b">{esc(c.artist)}<br>{esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def b10_poster(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    t = theme(ctx, ground="#e9e4da")
    w, h = fit_box(an["aspect"], W - 120, 760)
    x, y = (W - w) / 2, 300 + (760 - h) / 2
    css = f"""
    .bd{{left:60px;right:60px;top:60px;height:200px;border-bottom:3px solid {t['ink']}}}
    .sn{{left:60px;right:60px;top:50px;font:400 170px/1 'Unbounded';color:{t['ink']};letter-spacing:-.04em;white-space:nowrap}}
    .gr{{left:60px;right:60px;top:{H - 220}px;border-top:3px solid {t['ink']};display:grid;grid-template-columns:2fr 1fr;gap:30px;padding-top:16px;color:{t['ink']}}}
    .gr .k{{font:500 24px 'PlexMono';color:{t['accent']}}}
    .gr .v{{font:400 30px/1.15 'SpaceGrotesk';font-weight:500;margin-top:6px;max-height:110px;overflow:hidden}}
    """
    body = f"""<div class="abs bd"></div><div class="abs sn" data-deco><span data-fitw data-max="190" data-min="70">{esc(c.surname)}</span></div>{art(work.path, x, y, w, h)}
    <div class="abs gr"><div><div class="k">Work</div><div class="v" data-fit data-min="24">{esc(c.title)}</div></div><div><div class="k">Made by</div><div class="v">{esc(c.artist)}, {esc(c.date)}</div></div></div>"""
    return css, body, t["ground"]


BUILDERS = {
    "B01": b01_knockout,
    "B02": b02_year,
    "B03": b03_swiss,
    "B04": b04_spine,
    "B05": b05_aperture,
    "B06": b06_contact,
    "B08": b08_brutal,
    "B09": b09_echo,
    "B10": b10_poster,
}
