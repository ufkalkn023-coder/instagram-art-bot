"""Page shell for V2 designs: local OFL fonts, the shared fit script and image placement.

Pages load only local files (fonts from ``assets/cover_lab/fonts`` and artwork images);
the renderer refuses every other request (``editorial_slides.engine.Renderer``).
"""
from __future__ import annotations

import html
from dataclasses import dataclass

from src.design_library_v2.model import Work
from src.editorial_slides.engine import FIT_JS, FONTS, H, W

# CSS family -> [(file, weight range, style)]
FONT_TABLE: dict[str, list[tuple[str, str, str]]] = {
    "Bodoni Moda": [("BodoniModa-Variable.ttf", "400 900", "normal"), ("BodoniModa-Italic-Variable.ttf", "400 900", "italic")],
    "Cormorant Garamond": [("CormorantGaramond-Variable.ttf", "300 700", "normal"),
                           ("CormorantGaramond-Italic-Variable.ttf", "300 700", "italic")],
    "Instrument Serif": [("InstrumentSerif-Regular.ttf", "400", "normal"), ("InstrumentSerif-Italic.ttf", "400", "italic")],
    "Fraunces": [("Fraunces-Variable.ttf", "100 900", "normal"), ("Fraunces-Italic-Variable.ttf", "100 900", "italic")],
    "Young Serif": [("YoungSerif-Regular.ttf", "400", "normal")],
    "Gloock": [("Gloock-Regular.ttf", "400", "normal")],
    "Gilda Display": [("GildaDisplay-Regular.ttf", "400", "normal")],
    "IBM Plex Mono": [("IBMPlexMono-Regular.ttf", "400", "normal"), ("IBMPlexMono-Medium.ttf", "500 700", "normal")],
    "IBM Plex Sans": [("IBMPlexSans-Regular.ttf", "400", "normal")],
    "Bricolage Grotesque": [("BricolageGrotesque-Variable.ttf", "200 800", "normal")],
    "Instrument Sans": [("InstrumentSans-Variable.ttf", "400 700", "normal")],
    "Libre Caslon Display": [("LibreCaslonDisplay-Regular.ttf", "400", "normal")],
    "Libre Caslon Text": [("LibreCaslonText-Variable.ttf", "400 700", "normal"),
                          ("LibreCaslonText-Italic-Variable.ttf", "400 700", "italic")],
    "Archivo": [("Archivo-Variable.ttf", "100 900", "normal")],
    "EB Garamond": [("EBGaramond-Variable.ttf", "400 800", "normal"), ("EBGaramond-Italic-Variable.ttf", "400 800", "italic")],
    "Literata": [("Literata-Variable.ttf", "200 900", "normal"), ("Literata-Italic-Variable.ttf", "200 900", "italic")],
    "Schibsted Grotesk": [("SchibstedGrotesk-Variable.ttf", "400 900", "normal")],
    "Italiana": [("Italiana-Regular.ttf", "400", "normal")],
    "Jost": [("Jost-Variable.ttf", "100 900", "normal")],
    "UnifrakturCook": [("UnifrakturCook-Bold.ttf", "700", "normal")],
    "Old Standard TT": [("OldStandard-Regular.ttf", "400", "normal"), ("OldStandard-Bold.ttf", "700", "normal"),
                        ("OldStandard-Italic.ttf", "400", "italic")],
    "Caveat": [("Caveat-Variable.ttf", "400 700", "normal")],
    "Manrope": [("Manrope-Variable.ttf", "200 800", "normal")],
    "Figtree": [("Figtree-Variable.ttf", "300 900", "normal")],
    "Spectral": [("Spectral-Regular.ttf", "400", "normal"), ("Spectral-SemiBold.ttf", "600", "normal"),
                 ("Spectral-Italic.ttf", "400", "italic")],
    "DM Serif Text": [("DMSerifText-Regular.ttf", "400", "normal"), ("DMSerifText-Italic.ttf", "400", "italic")],
    "JetBrains Mono": [("JetBrainsMono-Variable.ttf", "100 800", "normal")],
    "Alfa Slab One": [("AlfaSlabOne-Regular.ttf", "400", "normal")],
    "Libre Baskerville": [("LibreBaskerville-Variable.ttf", "400 700", "normal"),
                          ("LibreBaskerville-Italic-Variable.ttf", "400 700", "italic")],
    "Courier Prime": [("CourierPrime-Regular.ttf", "400", "normal"), ("CourierPrime-Bold.ttf", "700", "normal"),
                      ("CourierPrime-Italic.ttf", "400", "italic")],
    "Crimson Pro": [("CrimsonPro-Variable.ttf", "200 900", "normal")],
    "Hanken Grotesk": [("HankenGrotesk-Variable.ttf", "100 900", "normal")],
    "Comic Neue": [("ComicNeue-Bold.ttf", "700", "normal")],
    "Rubik": [("Rubik-Variable.ttf", "300 900", "normal")],
    "Gelasio": [("Gelasio-Variable.ttf", "400 700", "normal"), ("Gelasio-Italic-Variable.ttf", "400 700", "italic")],
    "Sora": [("Sora-Variable.ttf", "100 800", "normal")],
    "Outfit": [("Outfit-Variable.ttf", "100 900", "normal")],
    "Rozha One": [("RozhaOne-Regular.ttf", "400", "normal")],
    "Karla": [("Karla-Variable.ttf", "200 800", "normal"), ("Karla-Italic-Variable.ttf", "200 800", "italic")],
    "Bitter": [("Bitter-Variable.ttf", "100 900", "normal"), ("Bitter-Italic-Variable.ttf", "100 900", "italic")],
    "Sorts Mill Goudy": [("SortsMillGoudy-Regular.ttf", "400", "normal"), ("SortsMillGoudy-Italic.ttf", "400", "italic")],
    "Bebas Neue": [("BebasNeue-Regular.ttf", "400", "normal")],
    "Space Grotesk": [("SpaceGrotesk-Variable.ttf", "300 700", "normal")],
}

MONO = "'IBM Plex Mono', monospace"


def font_css() -> str:
    rules = []
    for family, files in FONT_TABLE.items():
        for file, weight, style in files:
            rules.append(f"@font-face{{font-family:'{family}';src:url('{(FONTS / file).as_uri()}');"
                         f"font-weight:{weight};font-style:{style};}}")
    return "\n".join(rules)


def missing_font_files() -> list[str]:
    return sorted({f for files in FONT_TABLE.values() for f, _, _ in files if not (FONTS / f).is_file()})


def esc(text: object) -> str:
    return html.escape(str(text or ""), quote=True)


def page_html(css: str, body: str, ground: str) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><style>
{font_css()}
*{{margin:0;padding:0;box-sizing:border-box}}
html,body{{width:{W}px;height:{H}px;overflow:hidden;background:{ground};-webkit-font-smoothing:antialiased;text-rendering:geometricPrecision}}
.cv{{position:relative;width:{W}px;height:{H}px;overflow:hidden}}
.abs{{position:absolute}}
.mono{{font-family:{MONO}}}
.bal{{text-wrap:balance}}
.clip{{position:absolute;overflow:hidden}}
img.art{{display:block;position:absolute;max-width:none}}
{css}
</style></head><body><div class="cv">{body}</div><script>document.body.offsetHeight;Promise.all([...document.fonts].map(f=>f.status==='unloaded'?f.load().catch(()=>null):f.loaded.catch(()=>null))).then(()=>document.fonts.ready).then(()=>{{{FIT_JS}}});</script></body></html>"""


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def contain(work: Work, box: Rect) -> Rect:
    """The work's own proportions, as large as fits in ``box``, centred."""
    ar = work.aspect
    if box.w / box.h > ar:
        h = box.h
        w = h * ar
    else:
        w = box.w
        h = w / ar
    return Rect(box.x + (box.w - w) / 2, box.y + (box.h - h) / 2, w, h)


def contain_bottom(work: Work, box: Rect) -> Rect:
    r = contain(work, box)
    return Rect(r.x, box.y + box.h - r.h, r.w, r.h)


def plate(work: Work, r: Rect, *, style: str = "", alt: str | None = None) -> str:
    """The whole work, uncropped, at rect ``r`` (callers pass a ``contain`` rect)."""
    return (f'<img class="art" src="{esc(work.uri)}" alt="{esc(alt or work.short)}" '
            f'style="left:{r.x:.1f}px;top:{r.y:.1f}px;width:{r.w:.1f}px;height:{r.h:.1f}px;{style}">')


def crop(work: Work, box: Rect, *, focus: tuple[float, float] | None = None, zoom: float = 1.0,
         style: str = "", inner: str = "", alt: str | None = None, cls: str = "") -> str:
    """Cover-fit the work into ``box`` at ``zoom`` with ``focus`` (0..1 of the image) centred when possible."""
    fx, fy = focus or work.focal
    ar = work.aspect
    if box.w / box.h > ar:
        iw = box.w * zoom
        ih = iw / ar
    else:
        ih = box.h * zoom
        iw = ih * ar
    left = min(0.0, max(box.w - iw, box.w / 2 - fx * iw))
    top = min(0.0, max(box.h - ih, box.h / 2 - fy * ih))
    return (f'<div class="clip {cls}" style="left:{box.x:.1f}px;top:{box.y:.1f}px;width:{box.w:.1f}px;height:{box.h:.1f}px;{style}">'
            f'<img class="art" src="{esc(work.uri)}" alt="{esc(alt or work.short)}" '
            f'style="left:{left:.1f}px;top:{top:.1f}px;width:{iw:.1f}px;height:{ih:.1f}px">{inner}</div>')


def point_in_crop(work: Work, box: Rect, focus: tuple[float, float], zoom: float, pt: tuple[float, float]) -> tuple[float, float]:
    """Where image point ``pt`` (0..1) lands on the page inside a ``crop`` with the same arguments."""
    fx, fy = focus
    ar = work.aspect
    if box.w / box.h > ar:
        iw = box.w * zoom
        ih = iw / ar
    else:
        ih = box.h * zoom
        iw = ih * ar
    left = min(0.0, max(box.w - iw, box.w / 2 - fx * iw))
    top = min(0.0, max(box.h - ih, box.h / 2 - fy * ih))
    return box.x + left + pt[0] * iw, box.y + top + pt[1] * ih
