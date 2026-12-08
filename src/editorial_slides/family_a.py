"""Family A: art book and luxury magazine inner slides (owner kept A01-A08 and A10)."""
from __future__ import annotations

from src.editorial_slides.analysis import analyze, contrast, crop_file, fit_box, hexc, mix, pick_detail, quiet_corner
from src.editorial_slides.engine import H, W, SlideContext, art, esc
from src.editorial_slides.work import SlideWork

BONE = (239, 234, 224)
INK = (24, 22, 20)


def theme(ctx: SlideContext, **defaults) -> dict:
    t = dict(ground=hexc(BONE), ink=hexc(INK), muted="#4b463e", accent="#1f45d6", rule="#cfc6b6")
    t.update(defaults)
    t.update(ctx.theme or {})
    return t


def a01_plate(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    c = work.credits
    an = analyze(work.path)
    by, bw = 150, 880
    bh = 940 if len(c.title) < 60 else 860
    w, h = fit_box(an["aspect"], bw, bh)
    x = (W - w) / 2
    y = by + (bh - h) * 0.42
    cap_y = y + h + 34
    css = f"""
    .rh{{top:58px;font:500 24px 'Hanken';letter-spacing:.32em;color:{t['ink']}}}
    .rh2{{top:52px;right:72px;font:italic 400 32px 'CormorantItalic';color:{t['muted']}}}
    .hr{{left:72px;right:72px;top:104px;height:1px;background:{t['rule']}}}
    .cap{{left:{x:.0f}px;top:{cap_y:.0f}px;width:{max(w, 560):.0f}px;color:{t['ink']}}}
    .pl{{font:500 24px 'PlexMono';color:{t['muted']};letter-spacing:.08em;margin-bottom:10px}}
    .ti{{font:italic 400 42px/1.12 'CormorantItalic';max-height:{H - cap_y - 120:.0f}px;overflow:hidden}}
    .cr{{font:400 26px/1.35 'Hanken';color:{t['muted']};margin-top:10px}}
    .fo{{bottom:52px;left:0;right:0;text-align:center;font:400 24px 'PlexMono';color:{t['muted']}}}
    """
    body = f"""<div class="abs rh" style="left:72px">ARTFOLIO</div><div class="abs rh2">{ctx.head('Collection')}</div><div class="abs hr"></div>
    {art(work.path, x, y, w, h)}
    <div class="abs cap"><div class="pl">Plate {ctx.number}</div><div class="ti bal" data-fit data-min="30">{esc(c.title)}</div>
    <div class="cr">{esc(c.artist)}, {esc(c.date)}</div></div><div class="abs fo">{ctx.number}</div>"""
    return css, body, t["ground"]


def a02_facing(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    base = an["accent"] or an["darkest"]
    field = mix(base, (18, 16, 14), 0.42)
    while contrast(field, (246, 240, 230)) < 7:
        field = mix(field, (12, 11, 10), 0.15)
    t = theme(ctx, field=hexc(field), paper=hexc(BONE))
    col = 400
    w, h = fit_box(an["aspect"], W - col - 120, H - 180)
    x = col + (W - col - w) / 2
    y = (H - h) / 2
    css = f"""
    .fld{{left:0;top:0;width:{col}px;height:{H}px;background:{t['field']}}}
    .no{{left:56px;top:64px;font:400 26px 'PlexMono';color:#efe8dc}}
    .tt{{left:56px;top:150px;width:{col - 100}px;height:760px;font:400 66px/1.06 'Bodoni';font-variation-settings:'opsz' 11;color:#f6f0e6;display:flex;align-items:flex-end}}
    .tt span{{display:block}}
    .ar{{left:56px;top:950px;width:{col - 100}px;font:400 28px/1.3 'InstrumentSans';color:#efe8dc}}
    .dt{{left:56px;bottom:64px;font:italic 400 34px 'CormorantItalic';color:#efe8dc}}
    """
    body = f"""<div class="abs fld"></div><div class="abs no">No. {ctx.number}</div>
    <div class="abs tt" data-fit data-min="40"><span class="bal">{esc(c.title)}</span></div>
    <div class="abs ar">{esc(c.artist)}</div><div class="abs dt">{esc(c.date)}</div>{art(work.path, x, y, w, h)}"""
    return css, body, t["paper"]


def a03_masthead(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    w, h = fit_box(an["aspect"], 960, 900)
    x = (W - w) / 2
    y = 70 + (900 - h) * 0.5
    css = f"""
    .sn{{left:44px;right:44px;bottom:-62px;height:330px;overflow:visible;font:700 300px/1 'Bodoni';font-variation-settings:'opsz' 11;color:{t['ink']};letter-spacing:-.02em;white-space:nowrap}}
    .meta{{right:62px;top:{y + h + 26:.0f}px;text-align:right;color:{t['ink']}}}
    .ti{{font:italic 400 36px/1.15 'InstrumentSerifItalic';max-width:620px;margin-left:auto}}
    .cr{{font:400 26px 'Hanken';color:{t['muted']};margin-top:6px}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs meta"><div class="ti bal">{esc(c.title)}</div><div class="cr">{esc(c.artist)}, {esc(c.date)}</div></div>
    <div class="abs sn" data-deco><span data-fitw data-max="330" data-min="120">{esc(c.surname.upper())}</span></div>"""
    return css, body, t["ground"]


def a04_index(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    if an["aspect"] <= 1.05:
        col = 340
        w, h = fit_box(an["aspect"], W - col - 60, H - 140)
        x, y = W - 50 - w, 70
        css = f"""
        .nu{{left:60px;top:40px;font:400 240px/1 'Bodoni';font-variation-settings:'opsz' 96;color:{t['ink']}}}
        .hr{{left:64px;top:330px;width:{col - 110}px;height:2px;background:{t['ink']}}}
        .tx{{left:64px;top:360px;width:{min(col - 90, x - 100):.0f}px;color:{t['ink']}}}
        .ti{{font:400 40px/1.12 'Cormorant';font-weight:500;max-height:520px;overflow:hidden}}
        .cr{{font:400 26px/1.4 'Hanken';color:{t['muted']};margin-top:18px}}
        """
    else:
        w, h = fit_box(an["aspect"], W - 120, 860)
        x, y = 60, max(400, (H - h) / 2 + 80)
        css = f"""
        .nu{{left:52px;top:36px;font:400 240px/1 'Bodoni';font-variation-settings:'opsz' 96;color:{t['ink']}}}
        .hr{{left:420px;top:92px;width:600px;height:2px;background:{t['ink']}}}
        .tx{{left:420px;top:118px;width:600px;color:{t['ink']}}}
        .ti{{font:500 42px/1.12 'Cormorant';max-height:{y - 160:.0f}px;overflow:hidden}}
        .cr{{font:400 26px/1.4 'Hanken';color:{t['muted']};margin-top:14px}}
        """
    body = f"""<div class="abs nu" data-deco>{ctx.number}</div><div class="abs hr"></div>
    <div class="abs tx"><div class="ti bal" data-fit data-min="30">{esc(c.title)}</div><div class="cr">{esc(c.artist)}<br>{esc(c.date)}</div></div>{art(work.path, x, y, w, h)}"""
    return css, body, t["ground"]


def a05_bleed_tab(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    t = theme(ctx, tab=hexc(BONE))
    side = quiet_corner(work.path)
    if 0.66 <= an["aspect"] <= 0.92:
        # cover crop: loses at most about 12% on one axis, never stretches
        if an["aspect"] > W / H:
            h, w = H, H * an["aspect"]
        else:
            w, h = W, W / an["aspect"]
        x, y = (W - w) / 2, (H - h) * 0.35
        ground = hexc(an["darkest"])
    else:
        w, h = fit_box(an["aspect"], W, H - 300)
        x, y = (W - w) / 2, (H - 300 - h) / 2 + 20
        ground = hexc(mix(an["darkest"], (12, 12, 12), 0.4))
    pos = "left:0" if side == "left" else "right:0"
    css = f"""
    .tab{{{pos};bottom:0;width:600px;padding:34px 44px 40px;background:{t['tab']};color:{t['ink']}}}
    .ti{{font:400 40px/1.12 'Fraunces';font-variation-settings:'opsz' 72,'SOFT' 50;max-height:180px;overflow:hidden}}
    .cr{{font:400 26px/1.35 'InstrumentSans';color:{t['muted']};margin-top:12px}}
    .nb{{font:500 24px 'PlexMono';color:{t['accent']};margin-bottom:14px}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs tab"><div class="nb">{ctx.number}</div><div class="ti bal" data-fit data-min="28">{esc(c.title)}</div><div class="cr">{esc(c.artist)}, {esc(c.date)}</div></div>"""
    return css, body, ground


def a06_loupe(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    dh = 840
    box = pick_detail(work.path, frac=0.34, aspect=W / dh).box
    det = crop_file(work.path, box, ctx.cache_dir)
    tw, th = fit_box(an["aspect"], 330, 400)
    tx, ty = 64, dh + 54
    lx, ly = tx + box[0] * tw, ty + box[1] * th
    lw, lh = (box[2] - box[0]) * tw, (box[3] - box[1]) * th
    css = f"""
    .det{{object-fit:cover}}
    .loc{{left:{lx:.1f}px;top:{ly:.1f}px;width:{lw:.1f}px;height:{lh:.1f}px;border:3px solid {t['accent']}}}
    .tx{{left:{tx + tw + 48:.0f}px;top:{dh + 50}px;right:64px;color:{t['ink']}}}
    .lb{{font:500 24px 'PlexMono';letter-spacing:.14em;color:{t['accent']}}}
    .ti{{font:italic 400 50px/1.08 'InstrumentSerifItalic';margin-top:16px;max-height:230px;overflow:hidden}}
    .cr{{font:400 28px/1.35 'Hanken';color:{t['muted']};margin-top:14px}}
    """
    body = f"""{art(det, 0, 0, W, dh, 'det')}
    {art(work.path, tx, ty, tw, th)}<div class="abs loc"></div>
    <div class="abs tx"><div class="lb">DETAIL</div><div class="ti bal" data-fit data-min="30">{esc(c.title)}</div><div class="cr">{esc(c.artist)}, {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def a07_tombstone(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    dom = max(an["colors"], key=lambda k: k["share"])["rgb"]
    dark = an["lum"] <= 0.32
    mat = mix(dom, (36, 32, 28), 0.55) if dark else mix(dom, (236, 230, 218), 0.62)
    # a dark dominant colour can leave a mid-grey mat: push it until the ink reads at 7:1
    ink_rgb = (243, 237, 226) if dark else (29, 27, 24)
    target = (12, 11, 10) if dark else (240, 235, 226)
    while contrast(mat, ink_rgb) < 7:
        mat = mix(mat, target, 0.15)
    t = theme(ctx, ground=hexc(mat), ink="#f3ede2" if dark else "#1d1b18", muted="#e6dfd2" if dark else "#3a362f")
    w, h = fit_box(an["aspect"], W - 260, H - 470)
    x = (W - w) / 2
    y = 130 + (H - 470 - h) * 0.5
    css = f"""
    .tb{{left:110px;right:110px;top:{y + h + 54:.0f}px;text-align:center;color:{t['ink']}}}
    .ar{{font:600 26px 'Cormorant';letter-spacing:.24em;text-transform:uppercase}}
    .ti{{font:italic 400 40px/1.15 'CormorantItalic';margin-top:12px;max-height:140px;overflow:hidden}}
    .dt{{font:500 26px 'Cormorant';letter-spacing:.12em;color:{t['ink']};margin-top:10px}}
    """
    body = f"""{art(work.path, x, y, w, h)}<div class="abs tb"><div class="ar">{esc(c.artist)}</div><div class="ti bal" data-fit data-min="30">{esc(c.title)}</div><div class="dt">{esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def a08_cinema(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    t = theme(ctx, ground="#0c0c0d", ink="#efe9df", muted="#a39b8e")
    if an["aspect"] >= 1.1:
        w, h = W, W / an["aspect"]
        if h > 760:
            w, h = fit_box(an["aspect"], W, 760)
    else:
        w, h = fit_box(an["aspect"], W - 200, 840)
    x = (W - w) / 2
    y = 160 + (840 - h) / 2
    css = f"""
    .hd{{left:0;right:0;top:70px;text-align:center;font:400 24px 'Hanken';letter-spacing:.42em;text-transform:uppercase;color:{t['muted']}}}
    .ft{{left:90px;right:90px;top:{y + h + 60:.0f}px;text-align:center;color:{t['ink']}}}
    .ti{{font:500 38px/1.25 'Cormorant';letter-spacing:.2em;text-transform:uppercase;max-height:150px;overflow:hidden}}
    .cr{{font:400 26px 'Hanken';letter-spacing:.08em;color:{t['muted']};margin-top:18px}}
    """
    body = f"""<div class="abs hd">{ctx.head('Artfolio')}</div>{art(work.path, x, y, w, h)}<div class="abs ft"><div class="ti bal" data-fit data-min="28">{esc(c.title)}</div><div class="cr">{esc(c.artist)}  ·  {esc(c.date)}</div></div>"""
    return css, body, t["ground"]


def a10_marginalia(work: SlideWork, ctx: SlideContext):
    t = theme(ctx)
    an = analyze(work.path)
    c = work.credits
    if an["aspect"] <= 1.0:
        w, h = fit_box(an["aspect"], 800, H - 140)
        x, y = 70, (H - h) / 2
        css = f"""
        .mg{{left:{x + w + 36:.0f}px;top:{y + h:.0f}px;width:{h:.0f}px;height:{W - x - w - 70:.0f}px;transform-origin:0 0;transform:rotate(-90deg);color:{t['ink']};overflow:hidden;display:flex;flex-direction:column;justify-content:flex-start;font-size:40px}}
        .mg b{{font:500 24px 'PlexMono';color:{t['accent']}}}
        .mg i{{font-family:'CormorantItalic';font-style:italic;font-size:1em;line-height:1.1;margin-top:6px}}
        .mg span{{font:400 26px 'Hanken';color:{t['muted']};margin-top:8px}}
        """
        body = f"""{art(work.path, x, y, w, h)}<div class="abs mg" data-fit data-min="28"><b>{ctx.number}</b><i class="bal">{esc(c.title)}</i><span>{esc(c.artist)}, {esc(c.date)}</span></div>"""
    else:
        w, h = fit_box(an["aspect"], W - 140, 900)
        x, y = 70, (H - h - 220) / 2
        css = f"""
        .mg{{left:{W - 70 - 520}px;top:{y + h + 40:.0f}px;width:520px;text-align:right;color:{t['ink']}}}
        .mg b{{display:block;font:500 24px 'PlexMono';color:{t['accent']}}}
        .mg i{{display:block;font:italic 400 38px/1.15 'CormorantItalic';margin-top:8px}}
        .mg span{{display:block;font:400 26px 'Hanken';color:{t['muted']};margin-top:8px}}
        """
        body = f"""{art(work.path, x, y, w, h)}<div class="abs mg"><b>{ctx.number}</b><i class="bal">{esc(c.title)}</i><span>{esc(c.artist)}, {esc(c.date)}</span></div>"""
    return css, body, t["ground"]


BUILDERS = {
    "A01": a01_plate,
    "A02": a02_facing,
    "A03": a03_masthead,
    "A04": a04_index,
    "A05": a05_bleed_tab,
    "A06": a06_loupe,
    "A07": a07_tombstone,
    "A08": a08_cinema,
    "A10": a10_marginalia,
}
