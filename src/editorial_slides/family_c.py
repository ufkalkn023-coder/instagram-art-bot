"""Family C: museum, gallery and collection catalogue slides (owner kept all but C05 and C06)."""
from __future__ import annotations

from src.editorial_slides.analysis import analyze, crop_file, diverse_palette, fit_box, hexc, pick_detail
from src.editorial_slides.engine import H, W, SlideContext, art, esc
from src.editorial_slides.work import SlideWork


def theme(ctx: SlideContext, **d) -> dict:
    t = dict(ground="#f3f1ec", ink="#1b1b1a", muted="#4f4d48", accent="#8a3b2b", rule="#cfccc4")
    t.update(d)
    t.update(ctx.theme or {})
    return t


def c01_wall_label(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 880, 900)
    x, y = (W - w) / 2, 90 + (900 - h) * 0.6
    lw = 520
    lx = min(W - 70 - lw, x + w - lw) if w > lw + 40 else W - 70 - lw
    kind = f", {esc(c.kind)}" if c.kind and len(c.kind) < 28 else ""
    css = f"""
    .lb{{left:{lx:.0f}px;top:{y + h + 54:.0f}px;width:{lw}px;color:{t['ink']}}}
    .lb .a{{font:600 28px/1.2 'SpaceGrotesk'}}
    .lb .t{{font:italic 400 36px/1.12 'InstrumentSerifItalic';margin-top:8px;max-height:122px;overflow:hidden}}
    .lb .d{{font:400 26px/1.35 'InstrumentSans';color:{t['muted']};margin-top:8px}}
    .lb .r{{font:400 24px 'InstrumentSans';color:{t['muted']};margin-top:14px;padding-top:10px;border-top:1px solid {t['rule']}}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs lb"><div class="a">{esc(c.artist)}</div><div class="t bal" data-fit data-min="28">{esc(c.title)}</div>
    <div class="d">{esc(c.date)}{kind}</div><div class="r">{esc(c.museum)}. {esc(work.licence)}</div></div>"""
    return css, body, t["ground"]


def c02_entry(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#e9e7e2")
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 940, 760)
    x = 70
    y = 190 + (760 - h) / 2 if an["aspect"] > 1.2 else 190
    rows = [("Artist", c.artist), ("Date", c.date), ("Object", c.kind), ("Collection", c.museum)]
    grid = "".join(f'<div class="k">{k}</div><div class="v">{esc(v)}</div>' for k, v in rows if v)
    css = f"""
    .cn{{left:70px;top:58px;font:300 92px/1 'Fraunces';font-variation-settings:'opsz' 144;color:{t['ink']}}}
    .cn span{{font:400 26px 'InstrumentSans';letter-spacing:.12em;vertical-align:top;margin-right:14px;color:{t['muted']}}}
    .ti{{left:70px;right:70px;top:{y + h + 34:.0f}px;font:italic 400 40px/1.12 'FrauncesItalic';color:{t['ink']};max-height:100px;overflow:hidden}}
    .tb{{left:70px;right:70px;top:{y + h + 150:.0f}px;display:grid;grid-template-columns:200px 1fr;border-top:1px solid {t['ink']};color:{t['ink']}}}
    .k,.v{{border-bottom:1px solid {t['rule']};padding:8px 0}}
    .k{{font:400 24px 'InstrumentSans';color:{t['muted']};letter-spacing:.06em;text-transform:uppercase}}
    .v{{font:400 26px/1.25 'InstrumentSans'}}
    """
    body = f"""<div class="abs cn"><span>CAT.</span>{ctx.number}</div>{art(work.path, x, y, w, h)}<div class="abs ti bal" data-fit data-min="28">{esc(c.title)}</div><div class="abs tb">{grid}</div>"""
    return css, body, t["ground"]


def c03_specimen(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#dcd9d3")
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 760, 820)
    x, y = (W - w) / 2, 200 + (820 - h) / 2
    k, o = 36, 18
    marks = ""
    for mx, my, sx, sy in ((x, y, -1, -1), (x + w, y, 1, -1), (x, y + h, -1, 1), (x + w, y + h, 1, 1)):
        marks += f'<div class="abs mk" style="left:{mx + sx * o - (k if sx < 0 else 0):.0f}px;top:{my + sy * o:.0f}px;width:{k}px;height:1px"></div>'
        marks += f'<div class="abs mk" style="left:{mx + sx * o:.0f}px;top:{my + sy * o - (k if sy < 0 else 0):.0f}px;width:1px;height:{k}px"></div>'
    css = f"""
    .mk{{background:{t['ink']}}}
    .hd{{left:70px;right:70px;top:70px;display:flex;justify-content:space-between;font:400 24px 'PlexMono';color:{t['ink']}}}
    .ft{{left:70px;right:70px;top:{y + h + 70:.0f}px;text-align:center;color:{t['ink']}}}
    .ft .t{{font:500 36px/1.15 'SpaceGrotesk';max-height:90px;overflow:hidden}}
    .ft .c{{font:400 24px 'PlexMono';margin-top:12px;color:{t['muted']}}}
    """
    body = f"""<div class="abs hd"><span>OBJ. {ctx.number}</span><span>{esc(c.kind[:28])}</span></div>{art(work.path, x, y, w, h)}{marks}
    <div class="abs ft"><div class="t bal" data-fit data-min="26">{esc(c.title)}</div><div class="c">{esc(c.artist)}, {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def c04_record(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#fafaf8")
    an = analyze(work.path)
    c = work.credits
    pw, ph = W - 120, 760
    w, h = fit_box(an["aspect"], pw - 60, ph - 60)
    x, y = 60 + (pw - w) / 2, 150 + (ph - h) / 2
    fields = [("TITLE", c.title), ("MAKER", c.artist), ("DATE", c.date), ("CLASS", c.kind), ("SOURCE", c.museum), ("RIGHTS", work.licence)]
    rows = "".join(f'<div class="k">{k}</div><div class="v">{esc(v)}</div>' for k, v in fields if v)
    css = f"""
    .bar{{left:60px;right:60px;top:60px;height:54px;border-bottom:1px solid {t['ink']};display:flex;justify-content:space-between;align-items:center;font:400 24px 'PlexMono';color:{t['ink']}}}
    .pn{{left:60px;top:150px;width:{pw}px;height:{ph}px;background:#ecebe7}}
    .tb{{left:60px;right:60px;top:{150 + ph + 30}px;bottom:50px;display:grid;grid-template-columns:150px 1fr;align-content:start;column-gap:20px;color:{t['ink']};font-size:26px}}
    .k{{font:500 24px 'PlexMonoMed';color:{t['accent']};padding:7px 0;border-bottom:1px solid {t['rule']}}}
    .v{{font-family:'PlexSans';font-size:1em;line-height:1.25;padding:5px 0;border-bottom:1px solid {t['rule']}}}
    """
    body = f"""<div class="abs bar"><span>ARTFOLIO / {ctx.head('Collection')}</span><span>REC. {ctx.number}</span></div><div class="abs pn"></div>{art(work.path, x, y, w, h)}<div class="abs tb" data-fit data-min="24">{rows}</div>"""
    return css, body, t["ground"]


def c07_swatches(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#f2f0eb")
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 940, 820)
    x = 70
    y = 70 + (820 - h) * (0.5 if an["aspect"] > 1 else 0)
    sw = diverse_palette(work.path, 6)
    sws = "".join(f'<div class="sw"><div class="cl" style="background:{hexc(s)}"></div><div class="hx">{hexc(s).upper()}</div></div>' for s in sw)
    css = f"""
    .row{{left:70px;right:70px;top:{y + h + 40:.0f}px;display:grid;grid-template-columns:repeat({len(sw)},1fr);gap:10px}}
    .cl{{height:96px}}
    .hx{{font:400 24px 'PlexMono';color:{t['muted']};margin-top:8px}}
    .cp{{left:70px;right:70px;top:{y + h + 210:.0f}px;color:{t['ink']};display:flex;justify-content:space-between;gap:40px}}
    .cp .t{{font:italic 400 38px/1.12 'PlayfairItalic';max-width:640px;max-height:{H - y - h - 260:.0f}px;overflow:hidden}}
    .cp .c{{font:400 26px/1.35 'InstrumentSans';text-align:right;color:{t['muted']};min-width:240px}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs row">{sws}</div><div class="abs cp"><div class="t bal" data-fit data-min="28">{esc(c.title)}</div><div class="c">{esc(c.artist)}<br>{esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def c08_horizon(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#efede8")
    an = analyze(work.path)
    c = work.credits
    if an["aspect"] >= 1.2:
        h = min(W / an["aspect"], 820)
        w = h * an["aspect"]
    else:
        w, h = fit_box(an["aspect"], W - 140, 900)
    x = (W - w) / 2
    y = max(300, (H - h - 150) / 2 + 150)
    css = f"""
    .rw{{left:70px;right:70px;top:{y - 150:.0f}px;height:120px;display:grid;grid-template-columns:1.6fr 1fr .7fr;border-top:2px solid {t['ink']};color:{t['ink']}}}
    .rw div{{padding:14px 18px 0 0}}
    .rw div+div{{border-left:1px solid {t['rule']};padding-left:18px}}
    .rw .t{{font:400 32px/1.12 'Newsreader';overflow:hidden}}
    .rw .a{{font:400 26px/1.25 'InstrumentSans'}}
    .rw .d{{font:400 26px 'InstrumentSans';color:{t['muted']}}}
    .hd{{left:70px;top:70px;font:400 24px 'InstrumentSans';letter-spacing:.2em;text-transform:uppercase;color:{t['muted']}}}
    .ft{{right:70px;bottom:64px;font:400 24px 'InstrumentSans';color:{t['muted']}}}
    """
    body = f"""<div class="abs hd">{ctx.head('Collection')}</div><div class="abs rw"><div class="t" data-fit data-min="24">{esc(c.title)}</div><div class="a">{esc(c.artist)}</div><div class="d">{esc(c.date)}</div></div>{art(work.path, x, y, w, h)}<div class="abs ft">{ctx.number}</div>"""
    return css, body, t["ground"]


def c09_twoup(work: SlideWork, ctx: SlideContext):
    if ctx.companion is None:
        raise ValueError("C09 Two-Up Comparison needs ctx.companion")
    t = theme(ctx, ground="#f1efea")
    items = [work, ctx.companion]
    gap, m = 40, 60
    aspects = [analyze(i.path)["aspect"] for i in items]
    total_aspect = sum(aspects)
    parts, caps = "", ""

    def cap(i, k, left, top, width):
        c = k.credits
        return (
            f'<div class="abs cp" style="left:{left:.0f}px;top:{top:.0f}px;width:{width:.0f}px"><div class="m">{"ab"[i]}</div>'
            f'<div class="t" data-fit data-min="24">{esc(c.title)}</div><div class="c">{esc(c.artist)}, {esc(c.date)}</div></div>'
        )

    if total_aspect > 2.4:  # two wide works: stack them
        y = 170
        for i, k in enumerate(items):
            w, hh = fit_box(aspects[i], 640, 500)
            parts += art(k.path, m, y, w, hh)
            caps += cap(i, k, m + w + 34, y, W - m - w - 34 - m)
            y += hh + 50
    else:
        hh = min((W - 2 * m - gap) / total_aspect, 820)
        ws = [hh * a for a in aspects]
        x = (W - sum(ws) - gap) / 2
        y = 180 + (820 - hh) / 2
        for i, (k, w) in enumerate(zip(items, ws)):
            parts += art(k.path, x, y, w, hh)
            caps += cap(i, k, x, y + hh + 30, max(w, 300))
            x += w + gap
    css = f"""
    .hd{{left:60px;right:60px;top:70px;border-bottom:1px solid {t['ink']};padding-bottom:16px;font:400 26px 'InstrumentSans';color:{t['ink']};display:flex;justify-content:space-between}}
    .cp{{color:{t['ink']};max-height:240px}}
    .cp .m{{font:500 24px 'PlexMono';color:{t['accent']}}}
    .cp .t{{font:italic 400 32px/1.12 'InstrumentSerifItalic';margin-top:6px;max-height:110px}}
    .cp .c{{font:400 24px/1.3 'InstrumentSans';color:{t['muted']};margin-top:6px}}
    """
    body = f"""<div class="abs hd"><span>{ctx.head('Compare')}</span><span>{ctx.number}</span></div>{parts}{caps}"""
    return css, body, t["ground"]


def c10_chapter(work: SlideWork, ctx: SlideContext):
    t = theme(ctx, ground="#f4f2ed")
    an = analyze(work.path)
    c = work.credits
    sw = 300
    strip = crop_file(work.path, pick_detail(work.path, frac=0.5, aspect=sw / H).box, ctx.cache_dir)
    ax0 = sw + 70
    w, h = fit_box(an["aspect"], W - ax0 - 70, 700)
    x, y = ax0, H - 80 - h
    css = f"""
    .nu{{left:{ax0}px;top:60px;font:200 210px/1 'Fraunces';font-variation-settings:'opsz' 144;color:{t['ink']}}}
    .hd{{left:{ax0}px;right:70px;top:300px;font:400 26px 'InstrumentSans';letter-spacing:.16em;text-transform:uppercase;color:{t['accent']}}}
    .ti{{left:{ax0}px;right:70px;top:350px;height:{y - 350 - 120:.0f}px;font:400 46px/1.1 'Fraunces';font-variation-settings:'opsz' 72;color:{t['ink']}}}
    .cr2{{font:400 26px 'InstrumentSans';color:{t['muted']};margin-top:22px}}
    .dl{{left:12px;bottom:14px;padding:4px 10px;background:{t['ground']};font:500 24px 'PlexMono';color:{t['ink']}}}
    """
    body = f"""{art(strip, 0, 0, sw, H, style='object-fit:cover')}<div class="abs dl">DETAIL</div>
    <div class="abs nu" data-deco>{ctx.number}</div><div class="abs hd">{ctx.head('Chapter')}</div><div class="abs ti" data-fit data-min="26"><div class="bal">{esc(c.title)}</div><div class="cr2">{esc(c.artist)}, {esc(c.date)}</div></div>{art(work.path, x, y, w, h)}"""
    return css, body, t["ground"]


BUILDERS = {
    "C01": c01_wall_label,
    "C02": c02_entry,
    "C03": c03_specimen,
    "C04": c04_record,
    "C07": c07_swatches,
    "C08": c08_horizon,
    "C09": c09_twoup,
    "C10": c10_chapter,
}
