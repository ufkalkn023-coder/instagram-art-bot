"""Family N: adaptive slides from the Antigravity N2 studio (owner kept N2-05, N2-06, N2-08, N2-10).

Ported to the shared engine: same layouts, palettes and adaptive decisions, local fonts only.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

from src.editorial_slides.analysis import _thumb, analyze, ensure_contrast, fit_box, hexc
from src.editorial_slides.engine import SlideContext, art, esc
from src.editorial_slides.work import SlideWork

PALETTES = {
    "bone_cobalt": dict(ground="#F2EDE2", ink="#111317", muted="#4B4943", accent="#1438E0", hairline="#D4CCBC", mode="light"),
    "gallery_chalk": dict(ground="#F7F6F2", ink="#101114", muted="#4E4D48", accent="#C4251C", hairline="#DAD7CE", mode="light"),
    "cool_plaster": dict(ground="#EAECE9", ink="#161A1D", muted="#4A5258", accent="#1E4C7A", hairline="#CFD4CE", mode="light"),
    "parchment_umber": dict(ground="#EFE9DC", ink="#221A13", muted="#594C3F", accent="#8E3B1E", hairline="#D3C8B4", mode="light"),
    "silver_gelatin": dict(ground="#EEEDE9", ink="#111112", muted="#4E4E52", accent="#B8251C", hairline="#CFCDC6", mode="light"),
    "warm_limestone": dict(ground="#E7E1D5", ink="#191714", muted="#504A41", accent="#7A2322", hairline="#CAC0AE", mode="light"),
    "obsidian_matte": dict(ground="#101113", ink="#F4F0E8", muted="#B6B0A4", accent="#D64933", hairline="#2D2F34", mode="dark"),
    "espresso_linen": dict(ground="#1B1512", ink="#F5EFE4", muted="#BEB3A4", accent="#D8893E", hairline="#3A2F29", mode="dark"),
    "prussian_night": dict(ground="#121E30", ink="#F2EFE7", muted="#B0BCCB", accent="#DF6B43", hairline="#2A3E5C", mode="dark"),
    "pine_forest": dict(ground="#132E22", ink="#F4EFE5", muted="#B4C2B8", accent="#E0A44B", hairline="#284F3E", mode="dark"),
    "slate_blue_paper": dict(ground="#2B3948", ink="#F5F3EE", muted="#BCC7D1", accent="#E5B43C", hairline="#44576B", mode="dark"),
    "oxblood_field": dict(ground="#5E1720", ink="#F6EFE4", muted="#DFC7C1", accent="#E6B85C", hairline="#7E2B35", mode="dark"),
}


@lru_cache(maxsize=96)
def border_luminance(path: str) -> float:
    g = np.asarray(_thumb(path, 200, "L"), dtype=np.float32)
    h, w = g.shape
    bh, bw = max(2, h // 16), max(2, w // 16)
    vals = np.concatenate([g[:bh].ravel(), g[-bh:].ravel(), g[:, :bw].ravel(), g[:, -bw:].ravel()])
    return float(vals.mean() / 255)


def _palette(work: SlideWork, ctx: SlideContext, *, colour_field: bool = False, dark: bool | None = None) -> dict:
    an = analyze(work.path)
    lum, temp = an["lum"], an["temperature"]
    cat = str(work.record.get("category") or "")
    border = border_luminance(str(work.path))
    if colour_field:
        if cat in ("abstract_modern", "sculpture"):
            key = "prussian_night" if temp == "warm" else "oxblood_field"
        elif lum > 0.56:
            key = "pine_forest" if temp == "warm" else "prussian_night"
        elif temp == "cool":
            key = "oxblood_field"
        else:
            key = "slate_blue_paper" if lum < 0.32 else "pine_forest"
    elif dark:
        key = {"warm": "espresso_linen", "cool": "prussian_night"}.get(temp, "obsidian_matte")
    elif border > 0.72:
        key = "warm_limestone" if temp != "cool" else "cool_plaster"
    elif cat in ("historical_photograph", "engraving") or an["saturation"] < 0.12:
        key = "silver_gelatin"
    elif cat in ("miniature", "multi_panel"):
        key = "parchment_umber"
    else:
        key = "bone_cobalt" if temp == "warm" else "gallery_chalk"
    pal = dict(PALETTES[key], id=key)
    if an["accent"] and colour_field:
        acc = hexc(an["accent"])
        if ensure_contrast(acc, pal["ground"], 4.6) == acc:
            pal["accent"] = acc
    pal.update(ctx.theme or {})
    pal["ink"] = ensure_contrast(pal["ink"], pal["ground"], 7.0)
    pal["muted"] = ensure_contrast(pal["muted"], pal["ground"], 4.6)
    pal["accent"] = ensure_contrast(pal["accent"], pal["ground"], 4.6)
    return pal


def title_size(n: int, base: int, compact: float = 1.0, minimum: int = 30) -> tuple[int, float]:
    for limit, factor, lh in ((24, 1.0, 1.08), (48, 0.88, 1.12), (85, 0.74, 1.16), (130, 0.66, 1.18)):
        if n <= limit:
            return max(minimum, round(base * factor * compact)), lh
    return max(minimum, round(base * 0.60 * compact)), 1.20


def n2_05_spine_plate(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    pal = _palette(work, ctx, dark=False)
    spine_on_left = an["right_energy"] > an["left_energy"]  # spine opposite the heavier side
    spine_w = 152
    spine_bg = ctx.theme.get("spine_bg") if ctx.theme else None
    spine_bg = spine_bg or ("#111317" if an["saturation"] < 0.12 else ("#121E30" if an["temperature"] == "warm" else "#5E1720"))
    spine_ink = ensure_contrast("#F5F1E8", spine_bg, 7.0)
    # never truncate attribution: a long name moves to the footer, the spine carries date and medium
    spine_text = c.artist.upper() if len(c.artist) <= 24 else f"{c.date}  {c.kind.upper()}".strip()
    stage_left = spine_w + 48 if spine_on_left else 48
    stage_w = 1080 - spine_w - 96
    ts, lh = title_size(len(c.title), 44, 0.94)
    footer_h = 240 if len(c.title) <= 65 else 310
    pw, ph = fit_box(an["aspect"], stage_w, 1350 - footer_h - 130)
    px = stage_left + (stage_w - pw) / 2
    py = 60 + ((1350 - footer_h - 110) - ph) / 2
    css = f"""
    .spine{{left:{0 if spine_on_left else 1080 - spine_w}px;top:0;width:{spine_w}px;height:1350px;background:{spine_bg};display:flex;align-items:center;justify-content:center}}
    .spine-text{{writing-mode:vertical-rl;transform:rotate(180deg);font:700 74px 'BarlowCond';letter-spacing:.04em;color:{spine_ink};white-space:nowrap;max-height:1220px;overflow:hidden}}
    .footer{{left:{stage_left}px;bottom:52px;width:{stage_w}px;border-top:1px solid {pal['hairline']};padding-top:20px}}
    .title{{font:500 {ts}px/{lh} 'Playfair';color:{pal['ink']};margin-bottom:12px}}
    .meta-row{{display:flex;justify-content:space-between;align-items:baseline;gap:20px;font:400 24px 'PlexMono';color:{pal['muted']}}}
    """
    body = f"""<div class="abs spine"><div class="spine-text">{esc(spine_text)}</div></div>{art(work.path, px, py, pw, ph)}
    <div class="abs footer"><div class="title bal">{esc(c.title)}</div><div class="meta-row"><span>{esc(c.artist)}</span><span>{esc(c.date)}</span></div></div>"""
    return css, body, pal["ground"]


def n2_06_field_aperture(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    pal = _palette(work, ctx, colour_field=True)
    ts, lh = title_size(len(c.title), 46, 0.94)
    max_w = 820 if an["aspect"] >= 1.1 else 720
    max_h = 800 if len(c.title) <= 70 else 720
    pw, ph = fit_box(an["aspect"], max_w, max_h)
    px = (1080 - pw) / 2
    py = 126 + max(0, (max_h - ph) / 2)
    kicker = c.kind.upper() if c.kind else "COLLECTION"
    css = f"""
    .top-row{{left:72px;top:48px;width:936px;display:flex;justify-content:space-between;align-items:baseline;font:400 24px 'InstrumentSans'}}
    .kicker{{letter-spacing:.12em;text-transform:uppercase;color:{pal['accent']}}}
    .year{{color:{pal['muted']}}}
    .caption{{left:72px;bottom:56px;width:936px;text-align:center}}
    .title{{font:500 {ts}px/{lh} 'Bodoni';color:{pal['ink']};margin-bottom:14px}}
    .artist{{font:400 26px/1.3 'InstrumentSans';color:{pal['muted']}}}
    """
    body = f"""<div class="abs top-row"><div class="kicker">{esc(kicker)}</div><div class="year">{esc(c.date)}</div></div>{art(work.path, px, py, pw, ph)}
    <div class="abs caption"><div class="title bal">{esc(c.title)}</div><div class="artist">{esc(c.artist)}</div></div>"""
    return css, body, pal["ground"]


def n2_08_typographic_bridge(work: SlideWork, ctx: SlideContext):
    an = analyze(work.path)
    c = work.credits
    dark = an["lum"] < 0.22
    pal = _palette(work, ctx, dark=dark)
    if not ctx.theme and not dark:
        pal = dict(PALETTES["bone_cobalt"], id="bone_cobalt")
    if not ctx.theme:
        if pal["mode"] == "light":
            pal["accent"] = "#1438E0" if an["temperature"] != "cool" else "#C4251C"
        else:
            pal["accent"] = "#7BA4FF" if an["temperature"] != "cool" else "#F06B58"
    accent = ensure_contrast(pal["accent"], pal["ground"], 4.6)
    words = [w for w in c.artist.replace(",", " ").split() if len(w) > 1]
    anchor = c.surname.upper() if c.artist_identified else (words[-1].upper() if words else "ARCHIVE")
    if len(anchor) > 13:
        anchor = c.date.upper() if c.date else "STUDY"
    ts, lh = title_size(len(c.title), 42, 0.92)
    footer_h = 210 if len(c.title) <= 65 else 275
    pw, ph = fit_box(an["aspect"], 780, 1350 - 250 - footer_h)
    px = 1080 - 52 - pw
    kiss = 18 if an["top_energy"] <= an["bottom_energy"] and an["top_energy"] < an["density"] else -14
    anchor_top = 86
    py = anchor_top + 132 - kiss
    left_margin = px - 48
    bridge = c.date or c.kind
    css = f"""
    .top-bar{{left:52px;top:38px;width:976px;display:flex;justify-content:space-between;align-items:baseline;font:400 24px 'Schibsted';color:{pal['muted']}}}
    .anchor{{left:48px;top:{anchor_top}px;z-index:1;font:800 168px/.86 'BarlowCondXB';letter-spacing:-.02em;color:{pal['ink']};white-space:nowrap}}
    img.art{{z-index:2}}
    .bridge{{left:52px;top:{py + max(60, ph // 3):.0f}px;z-index:3;width:{max(160, left_margin - 12):.0f}px;font:italic 400 38px/1.15 'BodoniItalic';color:{accent}}}
    .footer{{left:52px;bottom:52px;width:976px;z-index:4;border-top:1px solid {pal['hairline']};padding-top:20px}}
    .title{{font:500 {ts}px/{lh} 'Bodoni';color:{pal['ink']};margin-bottom:10px}}
    .artist{{font:400 25px 'Schibsted';color:{pal['muted']}}}
    """
    bridge_html = f'<div class="abs bridge">{esc(bridge)}</div>' if left_margin >= 175 and bridge else ""
    body = f"""<div class="abs top-bar"><span>ARTFOLIO</span><span>{esc(c.museum)}</span></div>
    <div class="abs anchor" data-deco>{esc(anchor)}</div>{art(work.path, px, py, pw, ph)}{bridge_html}
    <div class="abs footer"><div class="title bal">{esc(c.title)}</div><div class="artist">{esc(c.artist)} ({esc(c.date)})</div></div>"""
    return css, body, pal["ground"]


def n2_10_gallery_stage(work: SlideWork, ctx: SlideContext, role: str = "closer"):
    an = analyze(work.path)
    c = work.credits
    pal = _palette(work, ctx, dark=an["lum"] < 0.38)
    ts, lh = title_size(len(c.title), 42, 0.92)
    label_on_top = role != "closer" and an["top_energy"] < an["bottom_energy"] * 0.85
    margin_h = 205 if len(c.title) <= 65 else 270
    max_h = 1350 - margin_h - 88
    pw, ph = fit_box(an["aspect"], 1000, max_h)
    px = (1080 - pw) / 2
    if label_on_top:
        label_top, py = 48, margin_h + 44 + (max_h - ph) / 2
    else:
        py, label_top = 44 + (max_h - ph) / 2, 1350 - margin_h - 24
    artist_date = f"{c.artist}  /  {c.date}" if c.date else c.artist
    mark = "ARTFOLIO ARCHIVE" if role == "closer" else c.museum
    css = f"""
    .label{{left:48px;top:{label_top:.0f}px;width:984px}}
    .title{{font:400 {ts}px/{lh} 'Gilda';color:{pal['ink']};margin-bottom:12px}}
    .sub-row{{display:flex;justify-content:space-between;align-items:baseline;gap:24px;font:400 25px 'Familjen';color:{pal['muted']}}}
    """
    body = f"""{art(work.path, px, py, pw, ph)}<div class="abs label"><div class="title bal">{esc(c.title)}</div>
    <div class="sub-row"><span>{esc(artist_date)}</span><span>{esc(mark)}</span></div></div>"""
    return css, body, pal["ground"]


BUILDERS = {
    "N2-05": n2_05_spine_plate,
    "N2-06": n2_06_field_aperture,
    "N2-08": n2_08_typographic_bridge,
    "N2-10": n2_10_gallery_stage,
}
