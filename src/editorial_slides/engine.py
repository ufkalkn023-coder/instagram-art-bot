"""HTML shell, local fonts and the Chromium renderer for editorial slides.

Pages load only local files (OFL fonts from assets/cover_lab/fonts and the artwork
image); no network requests, remote scripts or paid services are involved.
"""
from __future__ import annotations

import html
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

import numpy as np
from PIL import Image

from src.phone_legibility import check_image, slide_blocks
from src.phone_legibility import failure_codes as phone_failure_codes

if TYPE_CHECKING:
    from src.editorial_slides.work import SlideWork

W, H = 1080, 1350
REPO = Path(__file__).resolve().parents[2]
FONTS = REPO / "assets" / "cover_lab" / "fonts"
DEFAULT_CACHE = Path(tempfile.gettempdir()) / "artfolio_editorial_slides"

FONT_FILES = {
    "Bodoni": ("BodoniModa-Variable.ttf", "400 900"),
    "BodoniItalic": ("BodoniModa-Italic-Variable.ttf", "400 900"),
    "Cormorant": ("CormorantGaramond-Variable.ttf", "300 700"),
    "CormorantItalic": ("CormorantGaramond-Italic-Variable.ttf", "300 700"),
    "InstrumentSerif": ("InstrumentSerif-Regular.ttf", "400"),
    "InstrumentSerifItalic": ("InstrumentSerif-Italic.ttf", "400"),
    "Playfair": ("PlayfairDisplay-Variable.ttf", "400 900"),
    "PlayfairItalic": ("PlayfairDisplay-Italic-Variable.ttf", "400 900"),
    "Fraunces": ("Fraunces-Variable.ttf", "100 900"),
    "FrauncesItalic": ("Fraunces-Italic-Variable.ttf", "100 900"),
    "Newsreader": ("Newsreader-Regular.ttf", "400"),
    "EBGaramond": ("EBGaramond-Regular.ttf", "400"),
    "Gilda": ("GildaDisplay-Regular.ttf", "400"),
    "Anton": ("Anton-Regular.ttf", "400"),
    "BarlowCond": ("BarlowCondensed-Bold.ttf", "700"),
    "BarlowCondXB": ("BarlowCondensed-ExtraBold.ttf", "800"),
    "ArchivoBlack": ("ArchivoBlack-Regular.ttf", "400"),
    "SpaceGrotesk": ("SpaceGrotesk-Variable.ttf", "300 700"),
    "Syne": ("Syne-Variable.ttf", "400 800"),
    "Unbounded": ("Unbounded-Regular.ttf", "400"),
    "InstrumentSans": ("InstrumentSans-Regular.ttf", "400"),
    "Hanken": ("HankenGrotesk-Regular.ttf", "400"),
    "Schibsted": ("SchibstedGrotesk-Regular.ttf", "400"),
    "Familjen": ("FamiljenGrotesk-Regular.ttf", "400"),
    "PlexSans": ("IBMPlexSans-Regular.ttf", "400"),
    "PlexMono": ("IBMPlexMono-Regular.ttf", "400"),
    "PlexMonoMed": ("IBMPlexMono-Medium.ttf", "500"),
    "SpaceMono": ("SpaceMono-Regular.ttf", "400"),
}


def font_css() -> str:
    return "\n".join(
        f"@font-face{{font-family:'{fam}';src:url('{(FONTS / file).as_uri()}');font-weight:{weight};}}"
        for fam, (file, weight) in FONT_FILES.items()
    )


def esc(s: str | None) -> str:
    return html.escape(s or "", quote=True)


@dataclass
class SlideContext:
    """Per-slide inputs that are not part of the artwork: sequence number, run head, companion."""

    num: int = 3
    run_head: str | None = None
    companion: "SlideWork | None" = None
    theme: Mapping[str, str] = field(default_factory=dict)
    cache_dir: Path = DEFAULT_CACHE

    @property
    def number(self) -> str:
        return f"{self.num:02d}"

    def head(self, default: str) -> str:
        return esc(self.run_head or default)


def art(src: Path | str, x: float, y: float, w: float, h: float, cls: str = "", style: str = "") -> str:
    uri = Path(src).resolve().as_uri()
    return (
        f'<img class="art {cls}" src="{esc(uri)}" '
        f'style="left:{x:.1f}px;top:{y:.1f}px;width:{w:.1f}px;height:{h:.1f}px;{style}">'
    )


FIT_JS = """
document.querySelectorAll('[data-fit]').forEach(el => {
  const min = parseFloat(el.dataset.min || '20');
  let fs = parseFloat(getComputedStyle(el).fontSize);
  let guard = 0;
  while ((el.scrollHeight > el.clientHeight + fs * 0.12 || el.scrollWidth > el.clientWidth + 2) && fs > min && guard < 200) {
    fs -= 1; el.style.fontSize = fs + 'px'; guard++;
  }
});
document.querySelectorAll('[data-fitw]').forEach(el => {
  const box = el.parentElement.clientWidth; let fs = parseFloat(getComputedStyle(el).fontSize);
  const max = parseFloat(el.dataset.max || '600'); const min = parseFloat(el.dataset.min || '20');
  el.style.whiteSpace = 'nowrap'; el.style.display = 'inline-block';
  fs = Math.min(max, fs * box / Math.max(1, el.scrollWidth)); el.style.fontSize = fs + 'px';
  let g = 0; while (el.scrollWidth > box && fs > min && g < 100) { fs -= 1; el.style.fontSize = fs + 'px'; g++; }
});
window.__done = true;
"""

PROBE_JS = """
() => {
  const out = {texts: [], minFont: 999, artRects: [], overflow: []};
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n; while ((n = walker.nextNode())) {
    const t = n.textContent.trim(); if (!t) continue;
    const el = n.parentElement; const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) < 0.05) continue;
    const r = document.createRange(); r.selectNodeContents(n); const b = r.getBoundingClientRect();
    if (b.width < 1 || b.right < 0 || b.left > 1080 || b.bottom < 0 || b.top > 1350) continue;
    const fs = parseFloat(cs.fontSize);
    const deco = el.closest('[data-deco]') !== null;
    out.texts.push({t, fs, x: b.left, y: b.top, w: b.width, h: b.height, deco});
    if (!deco) out.minFont = Math.min(out.minFont, fs);
  }
  document.querySelectorAll('[data-fit]').forEach(el => {
    const fs = parseFloat(getComputedStyle(el).fontSize);
    const over = el.scrollHeight - el.clientHeight;
    // same tolerance as FIT_JS: line-height slack below the last baseline is not clipped text
    if (over > fs * 0.35 + 2) out.overflow.push({t: el.textContent.trim().slice(0, 40), over, fs});
  });
  document.querySelectorAll('img.art').forEach(i => { const b = i.getBoundingClientRect(); out.artRects.push([b.left, b.top, b.width, b.height]); });
  return out;
}
"""


def page_html(css: str, body: str, ground: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
{font_css()}
*{{margin:0;padding:0;box-sizing:border-box}}
html,body{{width:{W}px;height:{H}px;overflow:hidden;background:{ground};-webkit-font-smoothing:antialiased;text-rendering:geometricPrecision}}
.cv{{position:relative;width:{W}px;height:{H}px;overflow:hidden}}
.abs{{position:absolute}}
img.art{{display:block;position:absolute;object-fit:fill}}
.bal{{text-wrap:balance}}
{css}
</style></head><body><div class="cv">{body}</div><script>document.body.offsetHeight;Promise.all([...document.fonts].map(f=>f.status==='unloaded'?f.load().catch(()=>null):f.loaded.catch(()=>null))).then(()=>document.fonts.ready).then(()=>{{{FIT_JS}}});</script></body></html>"""


def text_contrast(img: Image.Image, box) -> float:
    """Estimated text contrast inside a text bbox: 95th vs 5th luminance percentile ratio."""
    x, y, w, h = [int(v) for v in box]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(img.width, x + w), min(img.height, y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return 21.0
    arr = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.float32) / 255
    lin = np.where(arr <= 0.03928, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)
    lum = lin @ [0.2126, 0.7152, 0.0722]
    hi, lo = np.percentile(lum, 95), np.percentile(lum, 5)
    return float((hi + 0.05) / (lo + 0.05))


MIN_FONT_PX = 24
MIN_TEXT_CONTRAST = 3.0  # pixel estimate inside text boxes; the palette itself targets 4.5-7


def qa_issues(probe: dict) -> list[str]:
    """Deterministic checks every rendered slide must pass before anyone reviews it."""
    issues = []
    if probe.get("size") != [W, H]:
        issues.append("wrong_size")
    if probe.get("em_dash"):
        issues.append("em_dash")
    if probe.get("minFont", 999) < MIN_FONT_PX:
        issues.append("font_below_24px")
    if probe.get("overflow"):
        issues.append("text_clipped")
    if any(c < MIN_TEXT_CONTRAST for c in probe.get("contrast", [])):
        issues.append("low_text_contrast")
    issues.extend(phone_failure_codes(probe.get("phone_legibility")))  # #25, src/phone_legibility.py
    return issues


class Renderer:
    """One headless Chromium page reused for a batch of slides.

    With ``browser`` the renderer borrows an already running Chromium (for example the
    per-thread browser Cover Lab shares in Studio) and only opens and closes its own
    context, so a host never runs two Chromium processes at once.
    """

    def __init__(self, cache_dir: Path = DEFAULT_CACHE, browser: Any = None):
        self.cache_dir = Path(cache_dir)
        self._borrowed = browser
        self._pw = None
        self._context = None

    def __enter__(self) -> "Renderer":
        if self._borrowed is not None:
            self.browser = self._borrowed
            self._context = self.browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=1)
            self.page = self._context.new_page()
        else:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self.browser = self._pw.chromium.launch(args=["--allow-file-access-from-files"])
            self.page = self.browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        # local files only: refuse anything that would leave the machine
        self.page.route("**/*", lambda route: route.continue_() if route.request.url.startswith("file://") else route.abort())
        return self

    def __exit__(self, *exc) -> None:
        if self._context is not None:
            self._context.close()
            return
        self.browser.close()
        self._pw.stop()

    def render_html(self, html_doc: str, out: Path) -> dict[str, Any]:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        src = self.cache_dir / "page.html"
        src.write_text(html_doc, encoding="utf-8")
        t0 = time.perf_counter()
        self.page.goto(src.as_uri())
        self.page.wait_for_function("window.__done === true", timeout=20000)
        self.page.wait_for_timeout(30)
        probe = self.page.evaluate(PROBE_JS)
        self.page.screenshot(path=str(out), type="jpeg", quality=92, clip={"x": 0, "y": 0, "width": W, "height": H})
        probe["render_ms"] = round((time.perf_counter() - t0) * 1000)
        img = Image.open(out)
        probe["size"] = list(img.size)
        probe["contrast"] = [
            round(text_contrast(img, (t["x"], t["y"], t["w"], t["h"])), 2) for t in probe["texts"] if not t["deco"]
        ]
        probe["art_share"] = round(sum(w * h for _, _, w, h in probe["artRects"]) / (W * H), 3)
        probe["em_dash"] = any("\u2014" in t["t"] for t in probe["texts"])
        probe["phone_legibility"] = check_image(out, slide_blocks(probe["texts"]))
        probe["qa_issues"] = qa_issues(probe)
        return probe
