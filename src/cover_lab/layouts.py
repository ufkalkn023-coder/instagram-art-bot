"""36 bespoke editorial cover composition layouts across 9 Artfolio design families.

Every layout produces self-contained 1080x1350 HTML/CSS/SVG using exclusively bundled
SIL OFL 1.1 fonts, authentic print grain/textures, multi-plane z-ordering, and
deterministic anti-overflow markup measured in Chromium before PNG capture.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path

from src.cover_lab.artwork_analysis import ArtworkVisualProfile
from src.cover_lab.creative_director import CreativeBrief
from src.cover_lab.headline_visibility import HEADLINE_STOPWORDS
from src.cover_lab.design_system import (
    CompositionSpec,
    PaletteSpec,
    TypographyPairing,
    apca_contrast_lc,
)


@dataclass
class PreparedAssets:
    """File URIs for pre-cropped / effect-processed images ready for HTML rendering."""

    main_uri: str
    foreground_uri: str | None = None
    foreground_confidence: float = 0.0
    mono_uri: str | None = None
    effect_uri: str | None = None
    frosted_uri: str | None = None
    roi_uris: list[str] | None = None
    strip_uris: list[str] | None = None
    gaze_slit_uri: str | None = None


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def _format_italic_headline(headline: str, accent_class: str = "hl-italic") -> str:
    """Elegantly italicize short editorial connectors inside mixed-serif headlines."""
    connectors = {"as", "a", "an", "of", "in", "the", "without", "behind", "beyond", "to", "for", "into", "and"}
    words = headline.split()
    if len(words) <= 2:
        return _esc(headline)
    out: list[str] = []
    italicized = False
    for idx, w in enumerate(words):
        if 0 < idx < len(words) - 1 and w.lower().strip(",:?") in connectors:
            out.append(f'<em class="{accent_class}">{_esc(w)}</em>')
            italicized = True
        else:
            out.append(_esc(w))
    if not italicized and len(words) >= 3:
        # Italicize final word for quiet editorial cadence
        out[-1] = f'<em class="{accent_class}">{out[-1]}</em>'
    return " ".join(out)


def _build_font_face_css(fonts_dir: Path, legacy_fonts_dir: Path) -> str:
    rules: list[str] = []
    specs = [
        ("Barlow Condensed", 600, "normal", fonts_dir / "BarlowCondensed-SemiBold.ttf"),
        ("Barlow Condensed", 700, "normal", fonts_dir / "BarlowCondensed-Bold.ttf"),
        ("Barlow Condensed", 800, "normal", fonts_dir / "BarlowCondensed-ExtraBold.ttf"),
        ("Anton", 400, "normal", fonts_dir / "Anton-Regular.ttf"),
        ("Bebas Neue", 400, "normal", fonts_dir / "BebasNeue-Regular.ttf"),
        ("Archivo Black", 400, "normal", fonts_dir / "ArchivoBlack-Regular.ttf"),
        ("Bodoni Moda", "400 900", "normal", fonts_dir / "BodoniModa-Variable.ttf"),
        ("Bodoni Moda", "400 900", "italic", fonts_dir / "BodoniModa-Italic-Variable.ttf"),
        ("Cormorant Garamond", "300 700", "normal", fonts_dir / "CormorantGaramond-Variable.ttf"),
        ("Cormorant Garamond", "300 700", "italic", fonts_dir / "CormorantGaramond-Italic-Variable.ttf"),
        ("Instrument Serif", 400, "normal", fonts_dir / "InstrumentSerif-Regular.ttf"),
        ("Instrument Serif", 400, "italic", fonts_dir / "InstrumentSerif-Italic.ttf"),
        ("Playfair Display", "400 900", "normal", fonts_dir / "PlayfairDisplay-Variable.ttf"),
        ("Playfair Display", "400 900", "italic", fonts_dir / "PlayfairDisplay-Italic-Variable.ttf"),
        ("Syne", "400 800", "normal", fonts_dir / "Syne-Variable.ttf"),
        ("Space Grotesk", "300 700", "normal", fonts_dir / "SpaceGrotesk-Variable.ttf"),
        ("Space Mono", 400, "normal", fonts_dir / "SpaceMono-Regular.ttf"),
        ("Space Mono", 700, "normal", fonts_dir / "SpaceMono-Bold.ttf"),
        ("Space Mono", 400, "italic", fonts_dir / "SpaceMono-Italic.ttf"),
        ("Oswald", "300 700", "normal", fonts_dir / "Oswald-Variable.ttf"),
        ("Fraunces", "300 900", "normal", fonts_dir / "Fraunces-Variable.ttf"),
        ("Fraunces", "300 900", "italic", fonts_dir / "Fraunces-Italic-Variable.ttf"),
        ("IBM Plex Mono", 400, "normal", fonts_dir / "IBMPlexMono-Regular.ttf"),
        ("IBM Plex Mono", 500, "normal", fonts_dir / "IBMPlexMono-Medium.ttf"),
        ("Inter", 400, "normal", legacy_fonts_dir / "Inter-Regular.ttf"),
        ("Inter", 600, "normal", legacy_fonts_dir / "Inter-Bold.ttf"),
        ("Inter", 700, "normal", legacy_fonts_dir / "Inter-Bold.ttf"),
        ("Source Serif 4", 400, "normal", legacy_fonts_dir / "source-serif" / "SourceSerif4-Regular.otf"),
        ("Source Sans 3", 400, "normal", legacy_fonts_dir / "source-sans" / "SourceSans3-Regular.otf"),
    ]
    # Phase 6 editorial library: static Regular-only OFL faces (see FONT_MANIFEST.json).
    # They are registered at 400 only; pages set font-synthesis:none so no faux bold/italic.
    for fam in (
        "Newsreader", "EB Garamond", "Libre Baskerville", "Gloock", "DM Serif Display",
        "Gilda Display", "Young Serif", "Noto Serif Display", "Spectral", "Hanken Grotesk",
        "Schibsted Grotesk", "Instrument Sans", "Familjen Grotesk", "Unbounded", "Archivo",
        "IBM Plex Sans",
    ):
        specs.append((fam, 400, "normal", fonts_dir / f"{fam.replace(' ', '')}-Regular.ttf"))
    for fam, weight, style, path in specs:
        if path.is_file():
            fmt = "opentype" if path.suffix.lower() == ".otf" else "truetype"
            rules.append(
                f'@font-face {{ font-family: "{fam}"; font-weight: {weight}; font-style: {style}; '
                f'src: url("{path.resolve().as_uri()}") format("{fmt}"); font-display: block; }}'
            )
    return "\n".join(rules)


def _texture_overlay_css(texture_id: str) -> str:
    opacity_map = {
        "cotton_paper": 0.045,
        "film_grain_35mm": 0.062,
        "risograph_duotone": 0.055,
        "halftone_screen": 0.032,
        "optical_weave": 0.032,
        "frosted_vignette": 0.035,
        "matte_clean": 0.018,
        "archival_sepia_tint": 0.052,
    }
    op = opacity_map.get(texture_id, 0.035)
    freq = "0.92" if "grain" in texture_id else "0.78"
    return f"""
    .canvas::after {{
      content: "";
      position: absolute;
      inset: 0;
      pointer-events: none;
      z-index: 95;
      opacity: {op};
      background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 220 220' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='{freq}' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");
    }}
    """


def _pick_on_accent_ink(accent_hex: str) -> str:
    lc_dark = abs(apca_contrast_lc("#111214", accent_hex))
    lc_light = abs(apca_contrast_lc("#FAF7F0", accent_hex))
    return "#111214" if lc_dark >= lc_light else "#FAF7F0"


def _size_for_single_word(text: str, max_px: int, target_width: int, condensed: bool = True) -> int:
    n = max(1, len(text.strip()))
    char_ratio = 0.44 if condensed else 0.62
    est = int(target_width / (n * char_ratio))
    return max(74, min(max_px, est))


def _size_for_multiline(headline: str, base_px: int, min_px: int = 62) -> int:
    n = len(headline.strip())
    if n <= 14:
        return base_px
    if n <= 24:
        return max(min_px, int(base_px * 0.84))
    if n <= 36:
        return max(min_px, int(base_px * 0.70))
    return max(min_px, int(base_px * 0.58))


# Italic correction (TeX's "\\/"): design-library fonts load one upright face, so Chromium
# synthesizes italic by slanting glyphs about 14 degrees. The slant pushes the top of the last
# glyph into the following word space while the advance width stays the same, which reads as
# "toGraveyard" in condensed faces. Measured loss is 0.14-0.16 em; the margin gives it back.
HEADLINE_TYPESETTING_CSS = """
    [data-role="headline"] em, [data-role="headline"] .hl-italic { margin-right: 0.12em; }
"""


def _autofit_script() -> str:
    """Deterministic Chromium DOM auto-fit & measurement hook run before screenshotting.

    Checks real container/canvas bounds and horizontal text overflow without falsely
    penalizing tight editorial display line-height ascender/descender overhang.
    """
    return """
    <script>
    window.__coverLabFitAndMeasure = function() {
      const canvasW = 1080;
      const canvasH = 1350;

      function measureNodeOverflow(el) {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        const isVertical = (style.writingMode || '').indexOf('vertical') !== -1;
        const parent = el.parentElement;
        const pRect = parent ? parent.getBoundingClientRect() : {left: 0, top: 0, right: canvasW, bottom: canvasH};
        const pStyle = parent ? window.getComputedStyle(parent) : null;
        const parentFixedH = parent && parent.className !== 'canvas' && pStyle && pStyle.overflow !== 'visible';

        let ovX = 0;
        let ovY = 0;
        if (isVertical) {
          if (rect.height > 1220) ovY = rect.height - 1220;
          if (rect.width > 260) ovX = rect.width - 260;
        } else {
          // Horizontal overflow only when text genuinely exceeds box width
          ovX = Math.max(0, el.scrollWidth - el.clientWidth - 2);
          // Vertical overflow only relative to enclosing container box (ignoring tight-leading glyph overhang)
          if (parent && parent.className !== 'canvas') {
            if (rect.bottom > pRect.bottom + 8) ovY = Math.max(ovY, rect.bottom - pRect.bottom);
            if (rect.right > pRect.right + 6) ovX = Math.max(ovX, rect.right - pRect.right);
          }
          if (parentFixedH) {
            if (el.scrollHeight > pRect.height + 10) ovY = Math.max(ovY, el.scrollHeight - pRect.height);
          }
        }
        const edgeRight = Math.max(0, rect.right - (canvasW - 16));
        const edgeBottom = Math.max(0, rect.bottom - (canvasH - 16));
        const edgeLeft = Math.max(0, 14 - rect.left);
        const edgeTop = Math.max(0, 14 - rect.top);
        return Math.max(ovX, ovY, edgeRight, edgeBottom, edgeLeft, edgeTop);
      }

      function textNodes(el) {
        const out = [];
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) out.push(n);
        return out;
      }

      // Words of one headline node with their DOM positions and boxes (Range rects, layout
      // untouched). Text that continues on the same line with no visible gap across an inline
      // element ("<em>Tables</em>.") is one word; a <br> or block boundary is a break.
      function headlineWords(el) {
        const fs = parseFloat(window.getComputedStyle(el).fontSize) || 16;
        const words = [];
        let prevEndsGlued = false;
        textNodes(el).forEach((n) => {
          const v = n.nodeValue;
          const italic = window.getComputedStyle(n.parentElement).fontStyle !== 'normal';
          const re = /[^\s\u00A0]+/g;
          let m;
          while ((m = re.exec(v))) {
            const r = document.createRange();
            r.setStart(n, m.index);
            r.setEnd(n, m.index + m[0].length);
            const rects = Array.from(r.getClientRects()).filter((b) => b.width > 0);
            if (!rects.length) continue;
            const b = rects[0];
            const last = words.length ? words[words.length - 1] : null;
            const glued = m.index === 0 && prevEndsGlued && last
              && Math.abs((b.top + b.bottom) / 2 - (last.y0 + last.y1) / 2) < fs * 0.5
              && b.left - last.x1 < fs * 0.15;
            if (glued) {
              last.text += m[0];
              last.x1 = Math.max(last.x1, b.right);
              last.endNode = n;
              last.endOffset = m.index + m[0].length;
            } else {
              words.push({text: m[0], x0: b.left, x1: b.right, y0: b.top, y1: b.bottom, italic: italic,
                          startNode: n, startOffset: m.index, endNode: n, endOffset: m.index + m[0].length});
            }
          }
          if (v.length) prevEndsGlued = !/[\s\u00A0]$/.test(v);
        });
        return {fs: fs, words: words};
      }

      function nodeLines(el) {
        const hw = headlineWords(el);
        const lines = [];
        const r1 = (x) => Math.round(x * 10) / 10;
        const box = (w) => ({text: w.text, x0: r1(w.x0), x1: r1(w.x1), y0: r1(w.y0), y1: r1(w.y1), italic: w.italic});
        if ((window.getComputedStyle(el).writingMode || '').indexOf('vertical') !== -1) {
          // Vertical lines are columns, and a rotated spine reverses screen order, so a column
          // ends where the next word (in DOM order) leaves its x band; reading order is kept.
          hw.words.forEach((w) => {
            const cx = (w.x0 + w.x1) / 2;
            const line = lines.length ? lines[lines.length - 1] : null;
            if (line && Math.abs(line.cx - cx) < hw.fs * 0.5) line.words.push(w); else lines.push({cx: cx, words: [w]});
          });
          return {words: hw.words.length, lines: lines.map((l) => l.words.map(box))};
        }
        hw.words.forEach((w) => {
          const cy = (w.y0 + w.y1) / 2;
          const line = lines.find((l) => Math.abs(l.cy - cy) < hw.fs * 0.5);
          if (line) line.words.push(w); else lines.push({cy: cy, words: [w]});
        });
        lines.sort((a, b) => a.cy - b.cy);
        return {
          words: hw.words.length,
          lines: lines.map((l) => l.words.sort((a, b) => a.x0 - b.x0).map(box)),
        };
      }

      function headlineLines() {
        const nodes = [];
        document.querySelectorAll('[data-role="headline"]').forEach((el) => {
          const cs = window.getComputedStyle(el);
          if (cs.display === 'none' || cs.visibility === 'hidden') return;
          nodes.push(nodeLines(el));
        });
        return {status: 'measured', nodes: nodes};
      }

      // No single word on the last line of a wrapped headline. Only when a node actually ends on
      // a lone word, its last two words (with anything inline between them, such as a rebus
      // picture) move into one no-wrap span. A no-break space is not enough: Chromium still
      // breaks next to an inline-block. Designed one-word stacks are left alone, matching the
      // QA rule in quality.py; sync mirrors get the same span so knockouts stay aligned.
      function hasWidow(el) {
        const lines = nodeLines(el).lines;
        const total = lines.reduce((n, ln) => n + ln.length, 0);
        return lines.length >= 2 && total >= 3 && lines[lines.length - 1].length === 1 && total > lines.length;
      }

      function keepLastTwoTogether(el) {
        const ws = window.getComputedStyle(el).whiteSpace || '';
        if (ws.indexOf('nowrap') !== -1 || ws.indexOf('pre') !== -1) return false;
        if (el.querySelector('.hl-keep')) return false;
        const words = headlineWords(el).words;
        if (words.length < 2) return false;
        const a = words[words.length - 2];
        const b = words[words.length - 1];
        const r = document.createRange();
        r.setStart(a.startNode, a.startOffset);
        r.setEnd(b.endNode, b.endOffset);
        const span = document.createElement('span');
        span.className = 'hl-keep';
        span.style.whiteSpace = 'nowrap';
        span.appendChild(r.extractContents());
        r.insertNode(span);
        return true;
      }

      function bindLastWords(el) {
        if (!keepLastTwoTogether(el)) return false;
        const group = el.getAttribute('data-sync-group');
        if (group) document.querySelectorAll('[data-sync-mirror="' + group + '"]').forEach(keepLastTwoTogether);
        return true;
      }

      const headlineNodes = Array.from(document.querySelectorAll('[data-role="headline"]'));
      headlineNodes.forEach((el) => { if (hasWidow(el)) bindLastWords(el); });

      function fitNode(el) {
        const minPx = parseFloat(el.getAttribute('data-min-px') || '54');
        const maxLines = parseInt(el.getAttribute('data-max-lines') || '4', 10);
        const style = window.getComputedStyle(el);
        const isVertical = (style.writingMode || '').indexOf('vertical') !== -1;
        let size = parseFloat(style.fontSize);

        for (let iter = 0; iter < 30; iter++) {
          const rect = el.getBoundingClientRect();
          const curStyle = window.getComputedStyle(el);
          const lh = parseFloat(curStyle.lineHeight) || (size * 1.0);
          const estLines = isVertical ? (rect.width / Math.max(1, lh)) : (rect.height / Math.max(1, lh));
          const ov = measureNodeOverflow(el);
          const tooManyLines = estLines > (maxLines + 0.42);
          if (ov <= 2 && !tooManyLines) break;
          if (size <= minPx) break;
          size = Math.max(minPx, Math.floor(size * 0.92));
          el.style.fontSize = size + 'px';
          const syncGroup = el.getAttribute('data-sync-group');
          if (syncGroup) {
            document.querySelectorAll('[data-sync-mirror="' + syncGroup + '"]').forEach((m) => {
              m.style.fontSize = size + 'px';
            });
          }
        }
      }

      const fitNodes = document.querySelectorAll('[data-autofit="true"]');
      fitNodes.forEach(fitNode);
      // Auto-fit can rewrap a node into a new widow; bind once more and refit that node.
      headlineNodes.forEach((el) => {
        if (hasWidow(el) && bindLastWords(el) && el.getAttribute('data-autofit') === 'true') fitNode(el);
      });

      let maxOverflow = 0;
      const clipped = [];
      let headlinePx = 0;
      let metaPx = 999;
      let hlIn1x1 = true;

      document.querySelectorAll('[data-role="headline"], [data-role="meta"], [data-role="brand"]').forEach((el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        const fs = parseFloat(style.fontSize) || 0;
        const role = el.getAttribute('data-role');
        if (role === 'headline') {
          headlinePx = Math.max(headlinePx, fs);
          if (rect.top < 115 || rect.bottom > 1235) {
            hlIn1x1 = false;
          }
        }
        if (role === 'meta') {
          metaPx = Math.min(metaPx, fs);
        }
        const localMax = measureNodeOverflow(el);
        if (localMax > maxOverflow) maxOverflow = localMax;
        if (localMax > 4) {
          clipped.push(role + ':' + Math.round(localMax) + 'px');
        }
      });

      if (window.__coverLabApplyCarve) window.__coverLabApplyCarve();

      return {
        max_overflow_px: Math.round(maxOverflow * 10) / 10,
        clipped_nodes: clipped,
        headline_font_px: Math.round(headlinePx || 80),
        meta_font_px: Math.round(metaPx === 999 ? 18 : metaPx),
        headline_within_1x1_crop: hlIn1x1,
        headline_lines: headlineLines()
      };
    };
    </script>
    """


def _occlusion_probe_script() -> str:
    """In-page hooks for pixel-truth headline visibility QA and in-family occlusion repair.

    - ``__coverLabOcclusionProbe()`` returns per-word headline boxes (Range.getClientRects,
      layout untouched), whether ``[data-occluder]`` layers exist, and shiftable blocks.
    - ``__coverLabOcclusionState(hideHeadline, hideOccluders)`` toggles visibility (layout
      preserved) for the four QA captures.
    - ``__coverLabApplyCarve()`` feather-masks ``[data-occluder="carve"]`` layers away from
      content words only when ``window.__coverLabCarveConfig`` is set by a repair pass.
    """
    stopwords = json.dumps(sorted(HEADLINE_STOPWORDS))
    return """
    <style>
      html.qa-hide-hl [data-role="headline"], html.qa-hide-hl [data-sync-mirror] { visibility: hidden !important; }
      html.qa-hide-occ [data-occluder] { visibility: hidden !important; }
      html.qa-hit-test * { pointer-events: auto !important; }
    </style>
    <script>
    (function() {
      const STOP = new Set(""" + stopwords + """);
      function norm(t) { return (t || '').replace(/^[^\\w&]+|[^\\w&]+$/g, '').toLowerCase(); }
      function isContent(t) { const n = norm(t); return /[a-z]/i.test(n) && !STOP.has(n); }

      function headlineWords() {
        const out = [];
        document.querySelectorAll('[data-role="headline"]').forEach((el, nodeIdx) => {
          const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
          let tn;
          while ((tn = walker.nextNode())) {
            const text = tn.nodeValue || '';
            const re = /\\S+/g;
            let m;
            while ((m = re.exec(text))) {
              const r = document.createRange();
              r.setStart(tn, m.index);
              r.setEnd(tn, m.index + m[0].length);
              const rects = Array.from(r.getClientRects()).filter((q) => q.width > 1 && q.height > 1);
              if (!rects.length) continue;
              out.push({
                text: m[0], node: nodeIdx,
                x0: Math.min(...rects.map((q) => q.left)), y0: Math.min(...rects.map((q) => q.top)),
                x1: Math.max(...rects.map((q) => q.right)), y1: Math.max(...rects.map((q) => q.bottom)),
              });
            }
          }
        });
        return out;
      }

      window.__coverLabOcclusionProbe = function() {
        const occluders = Array.from(document.querySelectorAll('[data-occluder]'))
          .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
          .map((el) => el.getAttribute('data-occluder'));
        const shiftNodes = [];
        document.querySelectorAll('[data-role="headline"]').forEach((el, nodeIdx) => {
          const spec = el.getAttribute('data-occlusion-shift');
          if (!spec) return;
          const [lo, hi] = spec.split(',').map(parseFloat);
          const r = el.getBoundingClientRect();
          shiftNodes.push({ node: nodeIdx, min_dy: Math.ceil(lo - r.top), max_dy: Math.floor(hi - r.bottom) });
        });
        // Pre-filter: a node is "occludable" when any [data-occluder] box overlaps one of its
        // words. Box overlap is conservative (alpha and z-order are ignored here); the pixel
        // captures decide afterwards, so a thin occluder can never slip between sample points.
        const words = headlineWords();
        const nodes = Array.from(document.querySelectorAll('[data-role="headline"]'));
        const occludable = new Set();
        const occRects = Array.from(document.querySelectorAll('[data-occluder]'))
          .map((el) => el.getBoundingClientRect())
          .filter((r) => r.width > 0 && r.height > 0);
        words.forEach((w) => {
          if (occRects.some((r) => r.left < w.x1 && r.right > w.x0 && r.top < w.y1 && r.bottom > w.y0)) {
            occludable.add(w.node);
          }
        });
        if (occluders.length) {
          document.documentElement.classList.add('qa-hit-test');
          try {
            words.forEach((w) => {
              if (occludable.has(w.node)) return;
              const el = nodes[w.node];
              for (let i = 0; i < 7 && !occludable.has(w.node); i++) {
                for (let j = 0; j < 3; j++) {
                  const x = w.x0 + (w.x1 - w.x0) * (i + 0.5) / 7;
                  const y = w.y0 + (w.y1 - w.y0) * (j + 0.5) / 3;
                  if (x < 0 || y < 0 || x >= 1080 || y >= 1350) continue;
                  for (const hit of document.elementsFromPoint(x, y)) {
                    if (hit === el || el.contains(hit) || hit.contains(el)) break;
                    if (hit.closest('[data-occluder]')) { occludable.add(w.node); break; }
                  }
                  if (occludable.has(w.node)) break;
                }
              }
            });
          } finally {
            document.documentElement.classList.remove('qa-hit-test');
          }
        }
        return {
          has_occluders: occluders.length > 0, occluders: occluders, words: words,
          occludable_nodes: Array.from(occludable), shift_nodes: shiftNodes,
        };
      };

      window.__coverLabOcclusionState = function(hideHeadline, hideOccluders) {
        document.documentElement.classList.toggle('qa-hide-hl', !!hideHeadline);
        document.documentElement.classList.toggle('qa-hide-occ', !!hideOccluders);
        return true;
      };

      window.__coverLabApplyCarve = function() {
        const cfg = window.__coverLabCarveConfig;
        if (!cfg) return 0;
        const pad = cfg.pad || 10;
        const feather = cfg.feather || 6;
        const holes = headlineWords().filter((w) => isContent(w.text));
        let applied = 0;
        document.querySelectorAll('[data-occluder="carve"]').forEach((el) => {
          const er = el.getBoundingClientRect();
          const W = Math.round(er.width), H = Math.round(er.height);
          if (!W || !H) return;
          const rects = holes.map((w) => {
            const x = Math.round(w.x0 - er.left - pad), y = Math.round(w.y0 - er.top - pad);
            const rw = Math.round(w.x1 - w.x0 + 2 * pad), rh = Math.round(w.y1 - w.y0 + 2 * pad);
            return `<rect x='${x}' y='${y}' width='${rw}' height='${rh}' rx='${pad}' fill='black'/>`;
          }).join('');
          const svg = `<svg xmlns='http://www.w3.org/2000/svg' width='${W}' height='${H}'>` +
            `<defs><filter id='f' x='-5%' y='-5%' width='110%' height='110%'><feGaussianBlur stdDeviation='${feather}'/></filter>` +
            `<mask id='m' maskUnits='userSpaceOnUse' x='0' y='0' width='${W}' height='${H}'>` +
            `<rect x='0' y='0' width='${W}' height='${H}' fill='white'/><g filter='url(#f)'>${rects}</g></mask></defs>` +
            `<rect x='0' y='0' width='${W}' height='${H}' fill='black' mask='url(#m)'/></svg>`;
          const uri = 'url("data:image/svg+xml;utf8,' + encodeURIComponent(svg) + '")';
          el.style.webkitMaskImage = uri;
          el.style.maskImage = uri;
          el.style.webkitMaskSize = W + 'px ' + H + 'px';
          el.style.maskSize = W + 'px ' + H + 'px';
          el.style.webkitMaskRepeat = 'no-repeat';
          el.style.maskRepeat = 'no-repeat';
          el.style.webkitMaskPosition = '0 0';
          el.style.maskPosition = '0 0';
          el.setAttribute('data-carved', String(holes.length));
          applied += 1;
        });
        return applied;
      };
    })();
    </script>
    """


def render_cover_html(
    *,
    brief: CreativeBrief,
    comp: CompositionSpec,
    palette: PaletteSpec,
    typo: TypographyPairing,
    visual_profile: ArtworkVisualProfile,
    assets: PreparedAssets,
    fonts_dir: Path,
    legacy_fonts_dir: Path,
    font_scale: float = 1.0,
) -> str:
    """Generate complete 1080x1350 editorial cover HTML for any of the 36 compositions."""
    font_css = _build_font_face_css(fonts_dir, legacy_fonts_dir)
    tex_css = _texture_overlay_css(brief.texture_id)
    accent_ink = _pick_on_accent_ink(palette.accent)
    swatches = list(visual_profile.pigment_swatches or ("#4B4237", "#7D6A54", "#A99375", "#2B2622", "#C9BCAA"))

    disp_fam = f'"{typo.display_family}", sans-serif'
    acc_fam = f'"{typo.accent_family}", serif'
    # Italic headline accents (connectors, the lower layer of split headlines) use the headline
    # font's own italic, never the serif accent face (owner decision 2026-12-10).
    hl_italic_fam = disp_fam
    meta_fam = f'"{typo.meta_family}", sans-serif'
    disp_transform = "uppercase" if typo.display_uppercase else "none"
    disp_track = f"{typo.display_tracking_em}em"

    hl = brief.headline
    hl_lines = brief.headline_lines if brief.headline_lines else [hl]
    top_word = hl_lines[0] if len(hl_lines) >= 1 else hl
    bot_word = hl_lines[-1] if len(hl_lines) >= 2 else ""
    conn = brief.italic_connector
    credit = brief.subline
    museum_line = f"{brief.museum}" if brief.museum else "Public Domain Archive"
    kicker = brief.kicker or "ARTFOLIO EDITION"
    accession = f"AF-{brief.artwork_id.upper()[:10]}"
    fx_pct = int(round(visual_profile.focal_xy[0] * 100))
    fy_pct = int(round(visual_profile.focal_xy[1] * 100))
    obj_pos = f"{fx_pct}% {fy_pct}%"

    roi_list = assets.roi_uris or [assets.main_uri] * 4
    while len(roi_list) < 4:
        roi_list.append(assets.main_uri)
    strip_list = assets.strip_uris or [assets.main_uri] * 3
    while len(strip_list) < 3:
        strip_list.append(assets.main_uri)

    engine = comp.layout_engine
    body_css = ""
    body_html = ""

    from src.cover_lab.layouts_editorial import EDITORIAL_LAYOUTS, EditorialContext, fit_box

    # Whole-work plates take the shape of the work, so ``object-fit: cover`` has nothing to cut.
    plate_ar = max(0.25, min(4.0, float(visual_profile.aspect_ratio or 0.8)))

    if engine in EDITORIAL_LAYOUTS:
        # Phase 6 parametric editorial library (grid-derived geometry, see layouts_editorial).
        body_css, body_html = EDITORIAL_LAYOUTS[engine](
            EditorialContext(
                brief=brief,
                comp=comp,
                palette=palette,
                typo=typo,
                profile=visual_profile,
                assets=assets,
                font_scale=font_scale,
            )
        )

    # =========================================================================
    # FAMILY A: LAYERED TYPOGRAPHY (4 compositions)
    # =========================================================================
    elif engine == "lt_dual_knockout_bridge":
        # Direct homage to prototype_b_layered_type.png!
        w_top = top_word
        w_bot = bot_word or top_word
        if w_top == w_bot and len(hl.split()) >= 2:
            parts = hl.split()
            w_top = " ".join(parts[: len(parts) // 2])
            w_bot = " ".join(parts[len(parts) // 2 :])
        top_sz = int(_size_for_single_word(w_top, 310, 960, condensed=True) * font_scale)
        bot_sz = int(_size_for_single_word(w_bot, 310, 960, condensed=True) * font_scale)
        shared_sz = min(top_sz, bot_sz)
        art_left, art_top, art_w, art_h = 248, 342, 770, 692
        bot_top = 894
        body_css = f"""
        .brand {{ position:absolute; top:48px; left:56px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; text-transform:uppercase; color:{palette.ink}; z-index:40; }}
        .credit {{ position:absolute; top:50px; right:60px; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; z-index:40; text-align:right; max-width:520px; }}
        .type-back {{ position:absolute; top:146px; left:48px; width:984px; font-family:"Barlow Condensed", {disp_fam}; font-weight:700; font-size:{shared_sz}px; line-height:0.84; letter-spacing:-0.015em; text-transform:uppercase; color:{palette.ink}; z-index:10; white-space:nowrap; }}
        .art-plane {{ position:absolute; left:{art_left}px; top:{art_top}px; width:{art_w}px; height:{art_h}px; overflow:hidden; z-index:20; background:{palette.surface}; }}
        .art-plane img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .conn-italic {{ position:absolute; left:48px; top:585px; width:190px; font-family:{hl_italic_fam}; font-style:italic; font-weight:400; font-size:94px; line-height:0.92; color:{palette.accent}; z-index:25; }}
        .bot-base {{ position:absolute; left:48px; top:{bot_top}px; width:984px; font-family:"Barlow Condensed", {disp_fam}; font-weight:700; font-size:{shared_sz}px; line-height:0.84; letter-spacing:-0.015em; text-transform:uppercase; color:{palette.ink}; z-index:26; white-space:nowrap; }}
        .bot-clip {{ position:absolute; left:{art_left}px; top:{art_top}px; width:{art_w}px; height:{art_h}px; overflow:hidden; z-index:28; pointer-events:none; }}
        .bot-inner {{ position:absolute; left:{48 - art_left}px; top:{bot_top - art_top}px; width:984px; font-family:"Barlow Condensed", {disp_fam}; font-weight:700; font-size:{shared_sz}px; line-height:0.84; letter-spacing:-0.015em; text-transform:uppercase; color:{palette.knockout_ink}; white-space:nowrap; }}
        .foot-museum {{ position:absolute; left:56px; bottom:46px; font-family:{meta_fam}; font-size:18px; letter-spacing:0.06em; color:{palette.muted_ink}; z-index:40; }}
        """
        conn_html = f'<div class="conn-italic">{_esc(conn)}</div>' if conn else f'<div class="conn-italic" style="font-size:32px;letter-spacing:0.04em;top:620px;">{_esc(kicker.lower())}</div>'
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="credit" data-role="meta">{_esc(credit)}</div>
        <div class="type-back" data-role="headline" data-autofit="true" data-max-lines="1" data-min-px="82">{_esc(w_top)}</div>
        <figure class="art-plane" data-occluder="solid"><img src="{assets.main_uri}" alt="" /></figure>
        {conn_html}
        <div class="bot-base" data-role="headline" data-autofit="true" data-max-lines="1" data-min-px="82" data-sync-group="knockout">{_esc(w_bot)}</div>
        <div class="bot-clip"><div class="bot-inner" data-sync-mirror="knockout">{_esc(w_bot)}</div></div>
        <div class="foot-museum" data-role="meta">{_esc(museum_line)}</div>
        """

    elif engine == "lt_subject_depth_sandwich":
        # True figure-background separation using Pillow foreground RGBA cutout!
        hl_sz = int(_size_for_single_word(top_word, 240, 960, condensed=True) * font_scale)
        use_fg = assets.foreground_uri is not None and assets.foreground_confidence >= 0.35
        fg_layer = (
            f'<img class="fg-cutout" data-occluder="carve" src="{assets.foreground_uri}" alt="" />'
            if use_fg
            else ""
        )
        # Ensure high-contrast backing behind top and bottom lines
        body_css = f"""
        .bg-art {{ position:absolute; inset:0; z-index:5; }}
        .bg-art img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; filter:contrast(1.04) saturate(0.95); }}
        .top-scrim {{ position:absolute; top:0; left:0; right:0; height:420px; background:linear-gradient(180deg, {palette.ground}F2 0%, {palette.ground}B8 58%, {palette.ground}00 100%); z-index:8; }}
        .type-behind {{ position:absolute; top:184px; left:48px; right:48px; font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.86; letter-spacing:{disp_track}; text-transform:uppercase; color:{palette.ink}; z-index:12; text-align:center; }}
        .fg-cutout {{ position:absolute; inset:0; width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; z-index:20; pointer-events:none; }}
        .front-band {{ position:absolute; left:56px; right:56px; bottom:56px; background:{palette.ground}; padding:28px 34px; z-index:30; border-top:4px solid {palette.accent}; display:flex; justify-content:space-between; align-items:flex-end; gap:24px; }}
        .front-title {{ font-family:{hl_italic_fam}; font-style:italic; font-size:{int(_size_for_multiline(bot_word or hl, 78, 56) * font_scale)}px; line-height:0.96; color:{palette.ink}; max-width:680px; }}
        .front-meta {{ font-family:{meta_fam}; font-size:18px; line-height:1.45; color:{palette.muted_ink}; text-align:right; max-width:260px; }}
        .brand {{ position:absolute; top:48px; left:56px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; z-index:40; }}
        .badge {{ position:absolute; top:48px; right:56px; font-family:{meta_fam}; font-size:18px; letter-spacing:0.12em; text-transform:uppercase; color:{palette.muted_ink}; z-index:40; }}
        """
        body_html = f"""
        <div class="bg-art"><img src="{assets.main_uri}" alt="" /></div>
        <div class="top-scrim"></div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="badge" data-role="meta">{_esc(kicker)}</div>
        <div class="type-behind" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="76" data-occlusion-shift="112,404">{_esc(top_word)}</div>
        {fg_layer}
        <div class="front-band">
          <div class="front-title" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="54">{_esc((conn + " " + bot_word).strip() if bot_word else hl)}</div>
          <div class="front-meta" data-role="meta">{_esc(credit)}<br/>{_esc(museum_line)}</div>
        </div>
        """

    elif engine == "lt_split_seam_bleed":
        # Pinterest Slice 4 NEW ART FEST: 52/48 vertical split + giant stacked words crossing the seam!
        seam_x = 558
        words = hl.split()
        # Group into 2-3 punchy stacked lines
        if len(words) <= 3:
            lines = words
        else:
            lines = [" ".join(words[:2]), " ".join(words[2:4]), " ".join(words[4:])]
            lines = [ln for ln in lines if ln]
        sz = int(_size_for_single_word(max(lines, key=len), 205, 860, condensed=True) * font_scale)
        lines_html = "<br/>".join(_esc(ln) for ln in lines)
        body_css = f"""
        .left-art {{ position:absolute; left:0; top:0; width:{seam_x}px; height:1350px; overflow:hidden; z-index:10; }}
        .left-art img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; filter:brightness(0.84) contrast(1.06); }}
        .right-field {{ position:absolute; left:{seam_x}px; top:0; right:0; height:1350px; background:{palette.ground}; z-index:10; }}
        .seam-line {{ position:absolute; left:{seam_x}px; top:0; width:2px; height:1350px; background:{palette.accent}; z-index:15; opacity:0.6; }}
        .brand {{ position:absolute; top:52px; right:56px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; z-index:40; }}
        .kicker {{ position:absolute; top:54px; left:56px; font-family:{meta_fam}; font-size:18px; letter-spacing:0.16em; text-transform:uppercase; color:#F7F4EC; background:rgba(14,14,16,0.58); padding:8px 14px; z-index:40; }}
        .type-right {{ position:absolute; left:340px; top:260px; width:684px; font-family:"Oswald", "Barlow Condensed", {disp_fam}; font-weight:700; font-size:{sz}px; line-height:0.88; letter-spacing:-0.015em; text-transform:uppercase; color:{palette.ink}; z-index:22; }}
        .clip-left {{ position:absolute; left:0; top:0; width:{seam_x}px; height:1350px; overflow:hidden; z-index:26; pointer-events:none; }}
        .type-left-inner {{ position:absolute; left:340px; top:260px; width:684px; font-family:"Oswald", "Barlow Condensed", {disp_fam}; font-weight:700; font-size:{sz}px; line-height:0.88; letter-spacing:-0.015em; text-transform:uppercase; color:{palette.knockout_ink}; }}
        .credit-box {{ position:absolute; left:{seam_x + 44}px; right:56px; bottom:58px; z-index:40; border-top:2px solid {palette.ink}; padding-top:18px; }}
        .credit-artist {{ font-family:{meta_fam}; font-size:20px; font-weight:700; color:{palette.ink}; }}
        .credit-museum {{ font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; margin-top:4px; }}
        """
        body_html = f"""
        <div class="left-art"><img src="{assets.main_uri}" alt="" /></div>
        <div class="right-field"></div>
        <div class="seam-line"></div>
        <div class="kicker" data-role="meta">{_esc(kicker)}</div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="type-right" data-role="headline" data-autofit="true" data-max-lines="4" data-min-px="76" data-sync-group="seam">{lines_html}</div>
        <div class="clip-left"><div class="type-left-inner" data-sync-mirror="seam">{lines_html}</div></div>
        <div class="credit-box">
          <div class="credit-artist" data-role="meta">{_esc(credit)}</div>
          <div class="credit-museum" data-role="meta">{_esc(museum_line)}</div>
        </div>
        """

    elif engine == "lt_glyph_aperture_mask":
        # Pinterest Slice 5 Z/D: Oversized SVG letterform acting as crisp aperture mask revealing artwork!
        glyph_char = next((ch.upper() for ch in hl if ch.isalpha()), "A")
        hl_sz = int(_size_for_multiline(hl, 108, 60) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:56px; left:64px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; z-index:30; }}
        .acc {{ position:absolute; top:58px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.12em; color:{palette.muted_ink}; z-index:30; }}
        .glyph-stage {{ position:absolute; left:64px; top:118px; width:952px; height:810px; z-index:15; }}
        .rule {{ position:absolute; left:64px; right:64px; top:948px; height:2px; background:{palette.ink}; opacity:0.25; }}
        .headline-area {{ position:absolute; left:64px; right:64px; top:974px; height:230px; z-index:25; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:52px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:19px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="acc" data-role="meta">{_esc(accession)}</div>
        <div class="glyph-stage">
          <svg width="952" height="810" viewBox="0 0 952 810" xmlns="http://www.w3.org/2000/svg">
            <defs>
              <clipPath id="glyphClip">
                <text x="476" y="725" text-anchor="middle" font-family="Archivo Black, Anton, sans-serif" font-size="860" font-weight="900">{_esc(glyph_char)}</text>
              </clipPath>
            </defs>
            <rect x="0" y="0" width="952" height="810" fill="{palette.surface}" opacity="0.55" />
            <image href="{assets.main_uri}" x="0" y="0" width="952" height="810" preserveAspectRatio="xMidYMid slice" clip-path="url(#glyphClip)" />
            <text x="476" y="725" text-anchor="middle" font-family="Archivo Black, Anton, sans-serif" font-size="860" font-weight="900" fill="none" stroke="{palette.ink}" stroke-width="3" opacity="0.22">{_esc(glyph_char)}</text>
          </svg>
        </div>
        <div class="rule"></div>
        <div class="headline-area"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="58">{_esc(hl)}</h1></div>
        <div class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></div>
        """

    # =========================================================================
    # FAMILY B: CINEMATIC EDITORIAL (4 compositions)
    # =========================================================================
    elif engine == "ce_widescreen_letterbox":
        hl_sz = int(_size_for_multiline(hl, 114, 62) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:62px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.36em; color:{palette.ink}; }}
        .kicker {{ position:absolute; top:112px; left:64px; right:64px; text-align:center; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.20em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .scope-frame {{ position:absolute; left:64px; top:226px; width:952px; height:432px; overflow:hidden; background:{palette.surface}; box-shadow:0 0 0 1px rgba(255,255,255,0.08); }}
        .scope-frame img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .ratio-tag {{ position:absolute; right:64px; top:672px; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.14em; color:{palette.muted_ink}; }}
        .hl-wrap {{ position:absolute; left:64px; right:64px; top:746px; text-align:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.98; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .billing {{ position:absolute; left:64px; right:64px; bottom:62px; border-top:1px solid {palette.muted_ink}; padding-top:22px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; letter-spacing:0.06em; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="kicker" data-role="meta">{_esc(kicker)}</div>
        <figure class="scope-frame"><img src="{assets.main_uri}" alt="" /></figure>
        <div class="ratio-tag" data-role="meta">2.39 : 1 STUDY</div>
        <div class="hl-wrap"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></div>
        <div class="billing" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></div>
        """

    elif engine == "ce_daylight_poster":
        hl_sz = int(_size_for_multiline(hl, 126, 62) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:54px; left:64px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .top-date {{ position:absolute; top:56px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        .hl-top {{ position:absolute; left:64px; right:64px; top:128px; height:286px; display:flex; align-items:flex-end; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; color:{palette.accent}; }}
        .tall-still {{ position:absolute; left:64px; right:64px; top:454px; height:768px; overflow:hidden; background:{palette.surface}; }}
        .tall-still img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .credit {{ position:absolute; left:64px; right:64px; bottom:50px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="top-date" data-role="meta">{_esc(brief.artwork_date or kicker)}</div>
        <div class="hl-top"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="60">{_format_italic_headline(hl)}</h1></div>
        <figure class="tall-still"><img src="{assets.main_uri}" alt="" /></figure>
        <div class="credit" data-role="meta"><span>{_esc(brief.artist)}</span><span>{_esc(museum_line)}</span></div>
        """

    elif engine == "ce_chiaroscuro_stage":
        # Natural shadow placement: pins an asymmetric editorial architectural slab to the calmest quadrant!
        hl_sz = int(_size_for_multiline(hl, 108, 60) * font_scale)
        is_top = visual_profile.calm_quadrant.startswith("top")
        card_pos = "top:124px;" if is_top else "bottom:112px;"
        card_align = "left:56px;" if visual_profile.calm_quadrant.endswith("left") else "right:56px;"
        body_css = f"""
        .stage-bg {{ position:absolute; inset:0; }}
        .stage-bg img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .frame-inset {{ position:absolute; inset:32px; border:1px solid rgba(246,241,232,0.28); pointer-events:none; z-index:20; }}
        .brand {{ position:absolute; top:56px; left:64px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; background:{palette.ground}E8; padding:10px 18px; z-index:35; }}
        .plaque {{ position:absolute; {card_pos} {card_align} width:760px; background:{palette.ground}EB; padding:42px 46px; z-index:30; border-left:5px solid {palette.accent}; }}
        .kicker {{ font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.2em; text-transform:uppercase; color:{palette.muted_ink}; margin-bottom:16px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ margin-top:24px; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="stage-bg"><img src="{assets.main_uri}" alt="" /></div>
        <div class="frame-inset"></div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="plaque">
          <div class="kicker" data-role="meta">{_esc(kicker)}</div>
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1>
          <div class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</div>
        </section>
        """

    elif engine == "ce_vertical_credits_strip":
        hl_sz = int(_size_for_multiline(hl, 98, 58) * font_scale)
        body_css = f"""
        .upper-frame {{ position:absolute; left:52px; right:52px; top:52px; height:846px; overflow:hidden; background:{palette.surface}; }}
        .upper-frame img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .billing-zone {{ position:absolute; left:52px; right:52px; top:926px; bottom:52px; border-top:2px solid {palette.ink}; padding-top:26px; display:flex; flex-direction:column; justify-content:space-between; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.95; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; max-width:940px; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .meta-row {{ display:flex; justify-content:space-between; align-items:flex-end; border-top:1px solid {palette.muted_ink}; padding-top:16px; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        .brand {{ font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        """
        body_html = f"""
        <figure class="upper-frame"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="billing-zone">
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="58">{_format_italic_headline(hl)}</h1>
          <div class="meta-row">
            <span data-role="meta">{_esc(credit)} · {_esc(museum_line)}</span>
            <span class="brand" data-role="brand">ARTFOLIO</span>
          </div>
        </section>
        """

    # =========================================================================
    # FAMILY C: COLOR BLOCK (4 compositions)
    # =========================================================================
    elif engine == "cb_vermilion_aperture":
        # Pinterest dominant pattern + elevated Prototype A
        hl_sz = int(_size_for_multiline(hl, 152, 68) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:72px; left:74px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .kicker {{ position:absolute; top:74px; right:74px; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.16em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .art-window {{ position:absolute; top:190px; right:74px; width:544px; height:420px; overflow:hidden; background:{palette.surface}; }}
        .art-window img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .hl-block {{ position:absolute; left:70px; right:70px; bottom:188px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.93; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ position:absolute; left:74px; right:74px; bottom:70px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:19px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="kicker" data-role="meta">{_esc(kicker)}</div>
        <figure class="art-window"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="hl-block"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="64">{_format_italic_headline(hl)}</h1></section>
        <footer class="credit" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "cb_horizon_curtain":
        # Pinterest Slice 3 col 5 & 8: Artwork peeks in top 42% anchored on upper subject, bold color curtain sweeps bottom 58%!
        hl_sz = int(_size_for_multiline(hl, 132, 64) * font_scale)
        body_css = f"""
        .top-peek {{ position:absolute; left:0; top:0; width:1080px; height:574px; overflow:hidden; }}
        .top-peek img {{ width:100%; height:100%; object-fit:cover; object-position:{fx_pct}% 16%; display:block; }}
        .curtain {{ position:absolute; left:0; top:574px; width:1080px; height:776px; background:{palette.ground}; padding:56px 72px 62px 72px; display:flex; flex-direction:column; justify-content:space-between; }}
        .kicker-row {{ display:flex; justify-content:space-between; align-items:center; font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.16em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; margin:24px 0; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .foot-row {{ display:flex; justify-content:space-between; align-items:flex-end; border-top:1px solid {palette.muted_ink}; padding-top:22px; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .credit {{ font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; text-align:right; }}
        """
        body_html = f"""
        <figure class="top-peek"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="curtain">
          <div class="kicker-row" data-role="meta"><span>{_esc(kicker)}</span><span>{_esc(accession)}</span></div>
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="62">{_format_italic_headline(hl)}</h1>
          <div class="foot-row">
            <span class="brand" data-role="brand">ARTFOLIO</span>
            <span class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</span>
          </div>
        </section>
        """

    elif engine == "cb_swiss_duotone_blocks":
        # Bauhaus / Swiss 3-zone chromatic grid
        hl_sz = int(_size_for_multiline(hl, 118, 60) * font_scale)
        body_css = f"""
        .accent-block {{ position:absolute; left:0; top:0; width:392px; height:810px; background:{palette.accent}; padding:56px 44px; display:flex; flex-direction:column; justify-content:space-between; }}
        .accent-kicker {{ font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.16em; text-transform:uppercase; color:{accent_ink}; }}
        .accent-num {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:132px; line-height:0.85; color:{accent_ink}; opacity:0.92; }}
        .art-cell {{ position:absolute; left:392px; top:0; width:688px; height:810px; overflow:hidden; background:{palette.surface}; }}
        .art-cell img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .brand {{ position:absolute; top:52px; right:54px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; background:{palette.ground}; padding:10px 16px; z-index:30; }}
        .lower-band {{ position:absolute; left:0; right:0; top:810px; bottom:0; background:{palette.ground}; padding:52px 64px 56px 64px; display:flex; flex-direction:column; justify-content:space-between; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .meta {{ display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; border-top:1px solid {palette.ink}; padding-top:18px; }}
        """
        body_html = f"""
        <div class="accent-block">
          <div class="accent-kicker" data-role="meta">{_esc(kicker)}</div>
          <div class="accent-num">01</div>
        </div>
        <figure class="art-cell"><img src="{assets.main_uri}" alt="" /></figure>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="lower-band">
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="60">{_esc(hl)}</h1>
          <div class="meta" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></div>
        </section>
        """

    elif engine == "cb_checker_gallery_strip":
        # Pinterest Slice 2 col 6: 2x2 harmonic color blocks holding crisp horizontal macro slices
        hl_sz = int(_size_for_multiline(hl, 102, 58) * font_scale)
        c1, c2, c3, c4 = palette.accent, "#E8BA1D", "#1943D6", "#123226"
        if palette.color_family == "red":
            c1, c2, c3, c4 = "#C4251C", "#E8BA1D", "#7BAFE3", "#123226"
        elif palette.color_family == "blue":
            c1, c2, c3, c4 = "#1943D6", "#E8BA1D", "#C4251C", "#EAE4D7"
        else:
            c1, c2, c3, c4 = "#C4251C", "#E8BA1D", "#7BAFE3", "#163A2B"
        body_css = f"""
        .head-band {{ position:absolute; left:64px; right:64px; top:56px; height:320px; display:flex; flex-direction:column; justify-content:space-between; }}
        .top-row {{ display:flex; justify-content:space-between; align-items:center; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .kicker {{ font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.15em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .grid-2x2 {{ position:absolute; left:64px; right:64px; top:412px; height:810px; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:1fr 1fr; gap:18px; }}
        .tile {{ position:relative; display:flex; align-items:center; justify-content:center; padding:34px; }}
        .slit {{ width:100%; height:136px; overflow:hidden; box-shadow:0 6px 24px rgba(0,0,0,0.18); }}
        .slit img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:46px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <header class="head-band">
          <div class="top-row"><span class="brand" data-role="brand">ARTFOLIO</span><span class="kicker" data-role="meta">{_esc(kicker)}</span></div>
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="58">{_esc(hl)}</h1>
        </header>
        <section class="grid-2x2">
          <div class="tile" style="background:{c1};"><div class="slit"><img src="{roi_list[0]}" alt="" /></div></div>
          <div class="tile" style="background:{c2};"><div class="slit"><img src="{roi_list[1]}" alt="" /></div></div>
          <div class="tile" style="background:{c3};"><div class="slit"><img src="{roi_list[2]}" alt="" /></div></div>
          <div class="tile" style="background:{c4};"><div class="slit"><img src="{roi_list[3]}" alt="" /></div></div>
        </section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    # =========================================================================
    # FAMILY D: QUIET EDITORIAL (4 compositions)
    # =========================================================================
    elif engine == "qe_monograph_plate":
        hl_sz = int(_size_for_multiline(hl, 96, 56) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:66px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.34em; color:{palette.ink}; }}
        .plate-num {{ position:absolute; top:112px; left:64px; right:64px; text-align:center; font-family:"IBM Plex Mono", {meta_fam}; font-size:17px; letter-spacing:0.16em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .plate-wrap {{ position:absolute; left:148px; right:148px; top:188px; height:676px; display:flex; align-items:center; justify-content:center; }}
        .plate-wrap img {{ max-width:100%; max-height:100%; width:auto; height:auto; display:block; box-shadow:0 16px 40px rgba(0,0,0,0.08); }}
        .hl-zone {{ position:absolute; left:96px; right:96px; top:912px; text-align:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:1.0; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ position:absolute; left:96px; right:96px; bottom:66px; text-align:center; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; letter-spacing:0.04em; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="plate-num" data-role="meta">MONOGRAPH PLATE · {_esc(brief.artwork_date or "ARCHIVE")}</div>
        <figure class="plate-wrap"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="56">{_format_italic_headline(hl)}</h1></section>
        <footer class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    elif engine == "qe_asym_margin_essay":
        hl_sz = int(_size_for_multiline(hl, 102, 56) * font_scale)
        plate_w, plate_h = fit_box(plate_ar, 548, 1094)
        body_css = f"""
        .left-col {{ position:absolute; left:64px; top:68px; bottom:68px; width:366px; display:flex; flex-direction:column; justify-content:space-between; }}
        .brand {{ font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .kicker {{ font-family:"IBM Plex Mono", {meta_fam}; font-size:17px; letter-spacing:0.16em; text-transform:uppercase; color:{palette.accent}; margin-top:16px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ border-top:1px solid {palette.muted_ink}; padding-top:18px; font-family:{meta_fam}; font-size:18px; line-height:1.45; color:{palette.muted_ink}; }}
        .right-plate {{ position:absolute; right:64px; top:{128 + (1094 - plate_h) // 2}px; width:{plate_w}px; height:{plate_h}px; overflow:hidden; background:{palette.surface}; }}
        .right-plate img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        """
        body_html = f"""
        <aside class="left-col">
          <div>
            <div class="brand" data-role="brand">ARTFOLIO</div>
            <div class="kicker" data-role="meta">{_esc(kicker)}</div>
          </div>
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="4" data-min-px="56">{_format_italic_headline(hl)}</h1>
          <div class="credit" data-role="meta">{_esc(credit)}<br/>{_esc(museum_line)}</div>
        </aside>
        <figure class="right-plate"><img src="{assets.main_uri}" alt="" /></figure>
        """

    elif engine == "qe_framed_index_card":
        # Pinterest Slice 3 col 1 Cool Jazz framed specimen card
        hl_sz = int(_size_for_multiline(hl, 108, 58) * font_scale)
        body_css = f"""
        .outer-frame {{ position:absolute; inset:44px; border:16px solid {palette.ink}; background:{palette.ground}; padding:54px 56px; display:flex; flex-direction:column; justify-content:space-between; }}
        .top-head {{ display:flex; justify-content:space-between; align-items:flex-start; border-bottom:2px solid {palette.ink}; padding-bottom:24px; }}
        .brand {{ font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .acc {{ font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; margin-top:20px; }}
        .center-specimen {{ width:472px; height:472px; margin:16px auto; overflow:hidden; border:1px solid {palette.ink}; background:{palette.surface}; }}
        .center-specimen img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .card-foot {{ border-top:1px solid {palette.muted_ink}; padding-top:20px; display:flex; justify-content:space-between; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="outer-frame">
          <div>
            <div class="top-head">
              <span class="brand" data-role="brand">ARTFOLIO</span>
              <span class="acc" data-role="meta">{_esc(accession)}</span>
            </div>
            <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="58">{_esc(hl)}</h1>
          </div>
          <figure class="center-specimen"><img src="{assets.main_uri}" alt="" /></figure>
          <footer class="card-foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        </div>
        """

    elif engine == "qe_double_rule_folio":
        hl_sz = int(_size_for_multiline(hl, 110, 58) * font_scale)
        plate_w, plate_h = fit_box(plate_ar, 944, 676)
        body_css = f"""
        .masthead {{ position:absolute; left:68px; right:68px; top:56px; border-top:3px solid {palette.ink}; border-bottom:1px solid {palette.ink}; padding:16px 0; display:flex; justify-content:space-between; align-items:center; }}
        .brand {{ font-family:{meta_fam}; font-size:21px; font-weight:700; letter-spacing:0.32em; color:{palette.ink}; }}
        .issue {{ font-family:"IBM Plex Mono", {meta_fam}; font-size:18px; letter-spacing:0.12em; color:{palette.muted_ink}; text-transform:uppercase; }}
        .hl-wrap {{ position:absolute; left:68px; right:68px; top:166px; height:320px; display:flex; align-items:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; color:{palette.accent}; }}
        .plate {{ position:absolute; left:{68 + (944 - plate_w) // 2}px; top:{522 + (676 - plate_h) // 2}px; width:{plate_w}px; height:{plate_h}px; overflow:hidden; background:{palette.surface}; }}
        .plate img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .foot {{ position:absolute; left:68px; right:68px; bottom:52px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <header class="masthead">
          <span class="brand" data-role="brand">ARTFOLIO</span>
          <span class="issue" data-role="meta">{_esc(kicker)} · {_esc(brief.artwork_date or "ESSAY")}</span>
        </header>
        <section class="hl-wrap"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <figure class="plate"><img src="{assets.main_uri}" alt="" /></figure>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    # =========================================================================
    # FAMILY E: FRAGMENT & DETAIL (4 compositions)
    # =========================================================================
    elif engine == "fd_macro_gaze_slit":
        # Pinterest Slice 3 col 2 & Slice 6 col 6: stark card + narrow piercing gaze slit
        hl_sz = int(_size_for_multiline(hl, 114, 60) * font_scale)
        slit_src = assets.gaze_slit_uri or assets.main_uri
        body_css = f"""
        .brand {{ position:absolute; top:68px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.34em; color:{palette.ink}; }}
        .slit-frame {{ position:absolute; left:72px; right:72px; top:456px; height:242px; overflow:hidden; border-top:2px solid {palette.ink}; border-bottom:2px solid {palette.ink}; background:{palette.surface}; }}
        .slit-frame img {{ width:100%; height:100%; object-fit:cover; object-position:50% 50%; display:block; }}
        .tick-l {{ position:absolute; left:52px; top:456px; width:14px; height:242px; border-left:2px solid {palette.accent}; }}
        .tick-r {{ position:absolute; right:52px; top:456px; width:14px; height:242px; border-right:2px solid {palette.accent}; }}
        .hl-top {{ position:absolute; left:72px; right:72px; top:166px; height:236px; display:flex; align-items:flex-end; justify-content:center; text-align:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .sub-note {{ position:absolute; left:120px; right:120px; top:766px; text-align:center; font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.14em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .credit {{ position:absolute; left:72px; right:72px; bottom:68px; text-align:center; font-family:{meta_fam}; font-size:19px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="hl-top"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <div class="tick-l"></div><div class="tick-r"></div>
        <figure class="slit-frame"><img src="{slit_src}" alt="" /></figure>
        <div class="sub-note" data-role="meta">{_esc(kicker)} · DETAIL FRAGMENT</div>
        <footer class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    elif engine == "fd_multi_scale_collage":
        # Evolved Prototype C: 4 distinct non-overlapping ROI details around asymmetric headline pocket
        hl_sz = int(_size_for_multiline(hl, 108, 58) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:58px; left:68px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .frag {{ position:absolute; overflow:hidden; background:{palette.surface}; }}
        .frag img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .f1 {{ left:68px; top:132px; width:348px; height:548px; }}
        .f2 {{ left:464px; top:154px; width:548px; height:254px; }}
        .hl-pocket {{ position:absolute; left:464px; top:456px; width:552px; height:296px; display:flex; align-items:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .f3 {{ left:148px; top:742px; width:268px; height:406px; }}
        .f4 {{ left:464px; top:794px; width:548px; height:412px; }}
        .credit {{ position:absolute; left:68px; bottom:54px; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <figure class="frag f1"><img src="{roi_list[0]}" alt="" /></figure>
        <figure class="frag f2"><img src="{roi_list[1]}" alt="" /></figure>
        <section class="hl-pocket"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="56">{_format_italic_headline(hl)}</h1></section>
        <figure class="frag f3"><img src="{roi_list[2]}" alt="" /></figure>
        <figure class="frag f4"><img src="{roi_list[3]}" alt="" /></figure>
        <footer class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    elif engine == "fd_specimen_triptych_strips":
        # Pinterest Slice 1 col 2: three vertical specimen strips on archival card stock
        hl_sz = int(_size_for_multiline(hl, 104, 58) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:60px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.34em; color:{palette.ink}; }}
        .strips {{ position:absolute; left:86px; right:86px; top:148px; height:676px; display:grid; grid-template-columns:1fr 1fr 1fr; gap:28px; }}
        .strip-col {{ display:flex; flex-direction:column; gap:14px; height:100%; min-height:0; overflow:hidden; }}
        .strip-img {{ flex:1; min-height:0; overflow:hidden; background:{palette.surface}; }}
        .strip-img img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .strip-idx {{ flex:0 0 auto; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.14em; color:{palette.muted_ink}; text-align:center; }}
        .hl-wrap {{ position:absolute; left:86px; right:86px; top:872px; height:290px; text-align:center; display:flex; align-items:center; justify-content:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ position:absolute; left:86px; right:86px; bottom:60px; text-align:center; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="strips">
          <div class="strip-col"><div class="strip-img"><img src="{strip_list[0]}" alt="" /></div><div class="strip-idx" data-role="meta">DETAIL 01</div></div>
          <div class="strip-col"><div class="strip-img"><img src="{strip_list[1]}" alt="" /></div><div class="strip-idx" data-role="meta">DETAIL 02</div></div>
          <div class="strip-col"><div class="strip-img"><img src="{strip_list[2]}" alt="" /></div><div class="strip-idx" data-role="meta">DETAIL 03</div></div>
        </section>
        <section class="hl-wrap"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="56">{_format_italic_headline(hl)}</h1></section>
        <footer class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    elif engine == "fd_extreme_closeup_overlay":
        # Pinterest Slice 5 col 4: macro close-up canvas intimacy with crisp floating editorial box
        hl_sz = int(_size_for_multiline(hl, 102, 58) * font_scale)
        macro_src = roi_list[0]
        body_css = f"""
        .macro-bg {{ position:absolute; inset:0; }}
        .macro-bg img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .brand {{ position:absolute; top:54px; left:56px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; background:{palette.ground}EC; padding:10px 18px; z-index:30; }}
        .center-card {{ position:absolute; left:112px; right:112px; bottom:96px; background:{palette.ground}F0; padding:42px 48px; text-align:center; z-index:25; }}
        .kicker {{ font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.18em; text-transform:uppercase; color:{palette.muted_ink}; margin-bottom:14px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ margin-top:20px; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="macro-bg"><img src="{macro_src}" alt="" /></div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="center-card">
          <div class="kicker" data-role="meta">{_esc(kicker)} · MACRO STUDY</div>
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="56">{_format_italic_headline(hl)}</h1>
          <div class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</div>
        </section>
        """

    # =========================================================================
    # FAMILY F: BOLD STATEMENT (4 compositions)
    # =========================================================================
    elif engine == "bs_brutalist_stack":
        # Pinterest Slice 2 BANG BANG / Slice 3 Nice & SELF
        hl_sz = int(_size_for_multiline(hl, 168, 72) * font_scale)
        body_css = f"""
        .top-bar {{ position:absolute; left:56px; right:56px; top:48px; display:flex; justify-content:space-between; align-items:center; }}
        .kicker {{ font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.14em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .hl-wall {{ position:absolute; left:52px; right:52px; top:142px; height:492px; display:flex; align-items:flex-start; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.88; letter-spacing:-0.025em; text-transform:uppercase; color:{palette.ink}; }}
        .plate {{ position:absolute; left:56px; right:56px; top:668px; height:556px; overflow:hidden; background:{palette.surface}; }}
        .plate img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .foot {{ position:absolute; left:56px; right:56px; bottom:48px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="top-bar"><span class="kicker" data-role="meta">{_esc(kicker)}</span><span class="brand" data-role="brand">ARTFOLIO</span></div>
        <section class="hl-wall"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="68">{_esc(hl)}</h1></section>
        <figure class="plate"><img src="{assets.main_uri}" alt="" /></figure>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "bs_censor_bar_portrait":
        # Pinterest Slice 2 col 4 & Slice 5 col 6: monochrome portrait sliced by electric signal bar!
        hl_sz = int(_size_for_multiline(hl, 92, 56) * font_scale)
        bar_top = max(320, min(680, int(1350 * visual_profile.gaze_band_y)))
        mono_src = assets.mono_uri or assets.main_uri
        body_css = f"""
        .mono-bg {{ position:absolute; inset:0; }}
        .mono-bg img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; filter:contrast(1.12); }}
        .brand {{ position:absolute; top:52px; left:56px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{accent_ink}; background:{palette.accent}; padding:10px 18px; z-index:35; }}
        .signal-bar {{ position:absolute; left:0; right:0; top:{bar_top}px; background:{palette.accent}; padding:34px 64px; z-index:30; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:-0.02em; text-transform:uppercase; color:{accent_ink}; }}
        .credit-strip {{ position:absolute; left:56px; right:56px; bottom:52px; background:{palette.ground}F0; padding:18px 24px; display:flex; justify-content:space-between; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.ink}; z-index:35; }}
        """
        body_html = f"""
        <div class="mono-bg"><img src="{mono_src}" alt="" /></div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="signal-bar"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="56">{_esc(hl)}</h1></section>
        <footer class="credit-strip" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "bs_diagonal_poster_cut":
        hl_sz = int(_size_for_multiline(hl, 134, 64) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:56px; left:64px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; z-index:30; }}
        .stepped-art {{ position:absolute; right:0; top:146px; width:740px; height:720px; overflow:hidden; clip-path:polygon(12% 0, 100% 0, 100% 100%, 0 100%, 0 24%, 12% 24%); background:{palette.surface}; z-index:15; }}
        .stepped-art img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .accent-bar {{ position:absolute; left:64px; top:146px; width:220px; height:14px; background:{palette.accent}; }}
        .kicker {{ position:absolute; left:64px; top:184px; width:240px; font-family:"Space Mono", {meta_fam}; font-size:18px; line-height:1.4; letter-spacing:0.12em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .hl-box {{ position:absolute; left:64px; right:64px; top:898px; height:320px; z-index:25; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.92; letter-spacing:{disp_track}; text-transform:uppercase; color:{palette.ink}; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:50px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="accent-bar"></div>
        <div class="kicker" data-role="meta">{_esc(kicker)}<br/>{_esc(brief.artwork_date)}</div>
        <figure class="stepped-art"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="hl-box"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="62">{_esc(hl)}</h1></section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "bs_typographic_wall_window":
        # Full-canvas stacked giant headline with a crisp central artwork window
        w_top = top_word
        w_bot = bot_word or hl
        sz = int(_size_for_single_word(max(w_top, w_bot, key=len), 220, 960, condensed=True) * font_scale)
        body_css = f"""
        .top-hl {{ position:absolute; left:52px; right:52px; top:68px; font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{sz}px; line-height:0.86; letter-spacing:-0.02em; text-transform:uppercase; color:{palette.ink}; text-align:center; }}
        .win {{ position:absolute; left:156px; right:156px; top:388px; height:574px; overflow:hidden; background:{palette.surface}; border:4px solid {palette.accent}; }}
        .win img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .bot-hl {{ position:absolute; left:52px; right:52px; top:992px; font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{sz}px; line-height:0.86; letter-spacing:-0.02em; text-transform:uppercase; color:{palette.ink}; text-align:center; }}
        .foot {{ position:absolute; left:56px; right:56px; bottom:44px; display:flex; justify-content:space-between; align-items:center; }}
        .brand {{ font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .credit {{ font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="top-hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="68">{_esc(w_top)}</div>
        <figure class="win"><img src="{assets.main_uri}" alt="" /></figure>
        <div class="bot-hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="68">{_esc((conn + " " + w_bot).strip())}</div>
        <footer class="foot"><span class="brand" data-role="brand">ARTFOLIO</span><span class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</span></footer>
        """

    # =========================================================================
    # FAMILY G: CONCEPTUAL EDITORIAL (4 compositions)
    # =========================================================================
    elif engine == "co_color_metaphor_diagram":
        # Generative optical diagram + real pigment swatch bar extracted from painting pixels!
        hl_sz = int(_size_for_multiline(hl, 108, 58) * font_scale)
        swatch_divs = "".join(
            f'<div class="sw" style="background:{sw};"><span>{sw}</span></div>'
            for sw in swatches[:5]
        )
        body_css = f"""
        .brand {{ position:absolute; top:56px; left:64px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; z-index:25; }}
        .acc {{ position:absolute; top:58px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; z-index:25; }}
        .svg-orbit {{ position:absolute; left:0; top:112px; width:1080px; height:640px; z-index:10; }}
        .specimen {{ position:absolute; left:340px; top:232px; width:400px; height:400px; border-radius:50%; overflow:hidden; border:3px solid {palette.ink}; z-index:18; }}
        .specimen img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .swatches {{ position:absolute; left:64px; right:64px; top:784px; height:84px; display:grid; grid-template-columns:repeat(5, 1fr); gap:12px; z-index:25; }}
        .sw {{ position:relative; border:1px solid rgba(0,0,0,0.14); }}
        .sw span {{ position:absolute; left:10px; bottom:8px; font-family:"Space Mono", {meta_fam}; font-size:17px; background:{palette.ground}E6; color:{palette.ink}; padding:2px 6px; }}
        .hl-zone {{ position:absolute; left:64px; right:64px; top:908px; height:290px; z-index:25; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.95; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:52px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="acc" data-role="meta">CHROMATIC STUDY · {_esc(accession)}</div>
        <svg class="svg-orbit" viewBox="0 0 1080 640" xmlns="http://www.w3.org/2000/svg">
          <circle cx="540" cy="320" r="290" fill="none" stroke="{palette.ink}" stroke-width="1.5" opacity="0.22" />
          <circle cx="540" cy="320" r="245" fill="none" stroke="{palette.accent}" stroke-width="2" stroke-dasharray="6 8" opacity="0.65" />
          <line x1="64" y1="320" x2="1016" y2="320" stroke="{palette.ink}" stroke-width="1" opacity="0.2" />
          <line x1="540" y1="20" x2="540" y2="620" stroke="{palette.ink}" stroke-width="1" opacity="0.2" />
          <circle cx="250" cy="320" r="14" fill="{swatches[0]}" />
          <circle cx="830" cy="320" r="14" fill="{swatches[1] if len(swatches) > 1 else palette.accent}" />
        </svg>
        <figure class="specimen"><img src="{assets.main_uri}" alt="" /></figure>
        <div class="swatches">{swatch_divs}</div>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_esc(hl)}</h1></section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "co_silhouette_aperture":
        # Architectural vaulted doorway / arch aperture masking the painting
        hl_sz = int(_size_for_multiline(hl, 108, 58) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:60px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.34em; color:{palette.ink}; }}
        .arch-wrap {{ position:absolute; left:186px; top:146px; width:708px; height:772px; border-radius:354px 354px 0 0; overflow:hidden; border:2px solid {palette.ink}; background:{palette.surface}; }}
        .arch-wrap img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .hl-zone {{ position:absolute; left:72px; right:72px; top:958px; text-align:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .credit {{ position:absolute; left:72px; right:72px; bottom:56px; text-align:center; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <figure class="arch-wrap"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <footer class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    elif engine == "co_dual_contrast_metaphor":
        # Half silver-gelatin monochrome vs half full pigment split along a sharp conceptual seam!
        hl_sz = int(_size_for_multiline(hl, 114, 60) * font_scale)
        mono_src = assets.mono_uri or assets.main_uri
        body_css = f"""
        .brand {{ position:absolute; top:54px; left:64px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .kicker {{ position:absolute; top:56px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.14em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .split-plate {{ position:absolute; left:64px; right:64px; top:136px; height:760px; display:grid; grid-template-columns:1fr 1fr; overflow:hidden; border:1px solid {palette.muted_ink}; }}
        .half {{ position:relative; overflow:hidden; }}
        .half img {{ position:absolute; top:0; width:952px; height:760px; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .half-left img {{ left:0; }}
        .half-right img {{ left:-476px; }}
        .axis-line {{ position:absolute; left:540px; top:120px; width:2px; height:792px; background:{palette.accent}; z-index:20; }}
        .hl-zone {{ position:absolute; left:64px; right:64px; top:944px; height:268px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.95; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; color:{palette.accent}; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:52px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="kicker" data-role="meta">CONTRAST STUDY · {_esc(kicker)}</div>
        <div class="split-plate">
          <div class="half half-left"><img src="{mono_src}" alt="" /></div>
          <div class="half half-right"><img src="{assets.main_uri}" alt="" /></div>
        </div>
        <div class="axis-line"></div>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "co_symbolic_collage_plate":
        hl_sz = int(_size_for_multiline(hl, 110, 58) * font_scale)
        sw0 = swatches[0]
        sw1 = swatches[1] if len(swatches) > 1 else palette.accent
        body_css = f"""
        .brand {{ position:absolute; top:58px; left:64px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .kicker {{ position:absolute; top:60px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:17px; color:{palette.muted_ink}; letter-spacing:0.12em; text-transform:uppercase; }}
        .geo-circle {{ position:absolute; left:64px; top:176px; width:360px; height:360px; border-radius:50%; background:{sw0}; opacity:0.88; z-index:10; }}
        .geo-bar {{ position:absolute; right:64px; top:570px; width:280px; height:180px; background:{sw1}; opacity:0.86; z-index:10; }}
        .art-plate {{ position:absolute; left:240px; top:216px; width:640px; height:510px; overflow:hidden; z-index:20; box-shadow:0 18px 46px rgba(0,0,0,0.16); }}
        .art-plate img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .callout-svg {{ position:absolute; inset:0; width:1080px; height:1350px; z-index:24; pointer-events:none; }}
        .hl-zone {{ position:absolute; left:64px; right:64px; top:820px; height:360px; z-index:28; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.95; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:54px; border-top:1px solid {palette.muted_ink}; padding-top:16px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="kicker" data-role="meta">{_esc(kicker)}</div>
        <div class="geo-circle"></div>
        <div class="geo-bar"></div>
        <figure class="art-plate"><img src="{assets.main_uri}" alt="" /></figure>
        <svg class="callout-svg" viewBox="0 0 1080 1350" xmlns="http://www.w3.org/2000/svg">
          <line x1="64" y1="774" x2="1016" y2="774" stroke="{palette.ink}" stroke-width="1" opacity="0.28" />
          <circle cx="240" cy="216" r="6" fill="{palette.accent}" />
          <circle cx="880" cy="726" r="6" fill="{palette.accent}" />
        </svg>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    # =========================================================================
    # FAMILY H: EXPERIMENTAL GRAPHIC DESIGN (4 compositions)
    # =========================================================================
    elif engine == "ex_risograph_duotone":
        # Authentic Pillow two-ink risograph overprint plate!
        hl_sz = int(_size_for_multiline(hl, 128, 62) * font_scale)
        riso_src = assets.effect_uri or assets.main_uri
        body_css = f"""
        .brand {{ position:absolute; top:52px; left:60px; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .reg {{ position:absolute; top:54px; right:60px; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        .riso-plate {{ position:absolute; left:60px; right:60px; top:126px; height:770px; overflow:hidden; border:2px solid {palette.ink}; }}
        .riso-plate img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .hl-zone {{ position:absolute; left:60px; right:60px; top:930px; height:290px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.92; letter-spacing:-0.025em; text-transform:uppercase; color:{palette.ink}; }}
        .foot {{ position:absolute; left:60px; right:60px; bottom:46px; display:flex; justify-content:space-between; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <div class="reg" data-role="meta">RISO EDITION · 2-INK PLATE</div>
        <figure class="riso-plate"><img src="{riso_src}" alt="" /></figure>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="60">{_esc(hl)}</h1></section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    elif engine == "ex_halftone_optical_screen":
        # Pinterest Slice 1 col 7 & 9 optical halftone macro print
        hl_sz = int(_size_for_multiline(hl, 108, 58) * font_scale)
        half_src = assets.effect_uri or roi_list[0]
        body_css = f"""
        .half-frame {{ position:absolute; left:60px; right:60px; top:60px; height:840px; overflow:hidden; background:{palette.surface}; }}
        .half-frame img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .brand {{ position:absolute; top:84px; right:84px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; background:{palette.ground}; padding:10px 18px; z-index:30; }}
        .strip {{ position:absolute; left:60px; right:60px; top:932px; bottom:56px; display:flex; flex-direction:column; justify-content:space-between; border-top:3px solid {palette.accent}; padding-top:24px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .foot {{ display:flex; justify-content:space-between; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <figure class="half-frame"><img src="{half_src}" alt="" /></figure>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="strip">
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_esc(hl)}</h1>
          <div class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></div>
        </section>
        """

    elif engine == "ex_kinetic_echo_type":
        # Pinterest Slice 6 col 1 frosted periphery + crystalline sharp focal window + staggered type
        hl_sz = int(_size_for_multiline(hl, 112, 58) * font_scale)
        frost_src = assets.frosted_uri or assets.main_uri
        body_css = f"""
        .frost-bg {{ position:absolute; inset:0; }}
        .frost-bg img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; filter:brightness(0.86); }}
        .brand {{ position:absolute; top:52px; left:56px; font-family:{meta_fam}; font-size:19px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; background:{palette.ground}EC; padding:10px 18px; z-index:30; }}
        .crystal {{ position:absolute; left:210px; top:168px; width:660px; height:640px; overflow:hidden; z-index:20; border:2px solid {palette.knockout_ink}; box-shadow:0 24px 64px rgba(0,0,0,0.34); }}
        .crystal img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .type-card {{ position:absolute; left:56px; right:56px; bottom:56px; background:{palette.ground}F2; padding:38px 46px; z-index:28; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.94; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .foot {{ margin-top:18px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="frost-bg"><img src="{frost_src}" alt="" /></div>
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <figure class="crystal"><img src="{assets.main_uri}" alt="" /></figure>
        <section class="type-card">
          <h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_esc(hl)}</h1>
          <div class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></div>
        </section>
        """

    elif engine == "ex_split_slice_displacement":
        # 5 vertical architectural slices subtly stepped on a Swiss baseline cadence
        hl_sz = int(_size_for_multiline(hl, 118, 60) * font_scale)
        offsets = [0, 34, -22, 42, -14]
        ribbons = []
        for idx, off in enumerate(offsets):
            left_px = 64 + idx * 194
            bg_shift = -(idx * 190)
            ribbons.append(
                f'<div class="rib" style="left:{left_px}px; top:{160 + off}px;">'
                f'<img src="{assets.main_uri}" style="left:{bg_shift}px;" alt="" /></div>'
            )
        body_css = f"""
        .kicker {{ position:absolute; top:56px; left:64px; font-family:"Space Mono", {meta_fam}; font-size:18px; letter-spacing:0.16em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .acc {{ position:absolute; top:56px; right:64px; font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.accent}; }}
        .rib {{ position:absolute; width:176px; height:648px; overflow:hidden; background:{palette.surface}; }}
        .rib img {{ position:absolute; top:0; width:952px; height:648px; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .hl-zone {{ position:absolute; left:64px; right:64px; top:888px; height:316px; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.93; letter-spacing:{disp_track}; text-transform:uppercase; color:{palette.ink}; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:50px; display:flex; justify-content:space-between; align-items:center; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .credit {{ font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="kicker" data-role="meta">{_esc(kicker)}</div>
        <div class="acc" data-role="meta">{_esc(accession)}</div>
        {"".join(ribbons)}
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="60">{_esc(hl)}</h1></section>
        <footer class="foot"><span class="brand" data-role="brand">ARTFOLIO</span><span class="credit" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</span></footer>
        """

    # =========================================================================
    # FAMILY I: ARCHIVAL SPINE & SPECIMEN (4 compositions)
    # =========================================================================
    elif engine == "as_criterion_vertical_spine":
        # Pinterest Slices 4 & 5: Dogville / Rosemary's Baby / Barry Lyndon / Persona vertical spine!
        spine_sz = int(_size_for_single_word(hl, 150, 1080, condensed=True) * font_scale)
        plate_w, plate_h = fit_box(plate_ar, 650, 760)
        body_css = f"""
        .spine-col {{ position:absolute; left:0; top:0; width:306px; height:1350px; border-right:2px solid {palette.muted_ink}; display:flex; align-items:center; justify-content:center; overflow:hidden; }}
        .spine-title {{ writing-mode:vertical-rl; transform:rotate(180deg); font-family:"Bebas Neue", "Barlow Condensed", {disp_fam}; font-weight:700; font-size:{spine_sz}px; line-height:0.9; letter-spacing:0.03em; text-transform:uppercase; color:{palette.ink}; max-height:1180px; text-align:center; }}
        .right-col {{ position:absolute; left:306px; top:0; right:0; height:1350px; padding:62px 62px 58px 62px; display:flex; flex-direction:column; justify-content:space-between; }}
        .top-meta {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid {palette.muted_ink}; padding-bottom:20px; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .kicker {{ font-family:"IBM Plex Mono", {meta_fam}; font-size:17px; letter-spacing:0.14em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .art-box {{ align-self:center; width:{plate_w}px; height:{plate_h}px; overflow:hidden; background:{palette.surface}; }}
        .art-box img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .dossier {{ border-top:2px solid {palette.accent}; padding-top:24px; }}
        .dossier-title {{ font-family:{acc_fam}; font-style:italic; font-size:40px; line-height:1.15; color:{palette.ink}; margin-bottom:14px; }}
        .dossier-meta {{ font-family:"IBM Plex Mono", {meta_fam}; font-size:18px; line-height:1.5; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <aside class="spine-col"><div class="spine-title" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="64">{_esc(hl)}</div></aside>
        <section class="right-col">
          <div class="top-meta"><span class="brand" data-role="brand">ARTFOLIO</span><span class="kicker" data-role="meta">{_esc(accession)}</span></div>
          <figure class="art-box"><img src="{assets.main_uri}" alt="" /></figure>
          <div class="dossier">
            <div class="dossier-title">{_esc(brief.artwork_title[:54])}</div>
            <div class="dossier-meta" data-role="meta">{_esc(credit)}<br/>{_esc(museum_line)}</div>
          </div>
        </section>
        """

    elif engine == "as_exhibition_pass_card":
        # Pinterest Slice 6 col 2: structured museum exhibition dossier / pass card
        hl_sz = int(_size_for_multiline(hl, 94, 56) * font_scale)
        body_css = f"""
        .card {{ position:absolute; inset:56px; border:2px solid {palette.ink}; display:flex; flex-direction:column; }}
        .row-top {{ display:grid; grid-template-columns:1fr 1fr; border-bottom:2px solid {palette.ink}; }}
        .cell {{ padding:24px 30px; }}
        .cell + .cell {{ border-left:2px solid {palette.ink}; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.28em; color:{palette.ink}; }}
        .lbl {{ font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.12em; text-transform:uppercase; color:{palette.muted_ink}; }}
        .hl-cell {{ padding:36px 34px; border-bottom:2px solid {palette.ink}; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .plate-cell {{ flex:1; min-height:0; overflow:hidden; padding:34px; display:flex; align-items:center; justify-content:center; background:{palette.surface}; }}
        .plate-inner {{ width:100%; height:100%; overflow:hidden; border:1px solid {palette.ink}; }}
        .plate-inner img {{ width:100%; height:100%; object-fit:cover; object-position:{obj_pos}; display:block; }}
        .row-bot {{ flex:0 0 auto; display:grid; grid-template-columns:2fr 1fr; border-top:2px solid {palette.ink}; }}
        .val {{ font-family:{meta_fam}; font-size:19px; color:{palette.ink}; margin-top:4px; }}
        """
        body_html = f"""
        <div class="card">
          <div class="row-top">
            <div class="cell"><div class="brand" data-role="brand">ARTFOLIO</div></div>
            <div class="cell"><div class="lbl" data-role="meta">DOSSIER · {_esc(accession)}</div></div>
          </div>
          <div class="hl-cell"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="56">{_esc(hl)}</h1></div>
          <div class="plate-cell"><figure class="plate-inner"><img src="{assets.main_uri}" alt="" /></figure></div>
          <div class="row-bot">
            <div class="cell"><div class="lbl">PROVENANCE</div><div class="val" data-role="meta">{_esc(credit)}</div></div>
            <div class="cell"><div class="lbl">COLLECTION</div><div class="val" data-role="meta">{_esc(museum_line[:32])}</div></div>
          </div>
        </div>
        """

    elif engine == "as_contact_sheet_index":
        # Pinterest Slice 4 col 5 & 9: 2x2 archival contact sheet numbered 01-04
        hl_sz = int(_size_for_multiline(hl, 98, 56) * font_scale)
        body_css = f"""
        .top {{ position:absolute; left:60px; right:60px; top:52px; display:flex; justify-content:space-between; align-items:center; }}
        .brand {{ font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.3em; color:{palette.ink}; }}
        .acc {{ font-family:"Space Mono", {meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        .hl-wrap {{ position:absolute; left:60px; right:60px; top:112px; height:236px; display:flex; align-items:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.95; letter-spacing:{disp_track}; text-transform:{disp_transform}; color:{palette.ink}; }}
        .sheet {{ position:absolute; left:60px; right:60px; top:376px; height:846px; display:grid; grid-template-columns:1fr 1fr; grid-template-rows:1fr 1fr; gap:20px; }}
        .frame {{ position:relative; display:flex; flex-direction:column; gap:10px; }}
        .frame-img {{ flex:1; overflow:hidden; background:{palette.surface}; border:1px solid {palette.muted_ink}; }}
        .frame-img img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .frame-num {{ font-family:"Space Mono", {meta_fam}; font-size:17px; color:{palette.muted_ink}; letter-spacing:0.1em; }}
        .foot {{ position:absolute; left:60px; right:60px; bottom:46px; display:flex; justify-content:space-between; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="top"><span class="brand" data-role="brand">ARTFOLIO</span><span class="acc" data-role="meta">CONTACT SHEET · {_esc(accession)}</span></div>
        <section class="hl-wrap"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="2" data-min-px="56">{_esc(hl)}</h1></section>
        <section class="sheet">
          <div class="frame"><div class="frame-img"><img src="{roi_list[0]}" alt="" /></div><div class="frame-num" data-role="meta">FIG 01 · PRIMARY</div></div>
          <div class="frame"><div class="frame-img"><img src="{roi_list[1]}" alt="" /></div><div class="frame-num" data-role="meta">FIG 02 · DETAIL</div></div>
          <div class="frame"><div class="frame-img"><img src="{roi_list[2]}" alt="" /></div><div class="frame-num" data-role="meta">FIG 03 · TEXTURE</div></div>
          <div class="frame"><div class="frame-img"><img src="{roi_list[3]}" alt="" /></div><div class="frame-num" data-role="meta">FIG 04 · STUDY</div></div>
        </section>
        <footer class="foot" data-role="meta"><span>{_esc(credit)}</span><span>{_esc(museum_line)}</span></footer>
        """

    else:  # as_arched_specimen_diptych (and safe fallback)
        # Pinterest Slice 4 col 9: Twin arched specimen panels with crisp archival badges
        hl_sz = int(_size_for_multiline(hl, 102, 58) * font_scale)
        body_css = f"""
        .brand {{ position:absolute; top:56px; left:64px; right:64px; text-align:center; font-family:{meta_fam}; font-size:20px; font-weight:700; letter-spacing:0.34em; color:{palette.ink}; }}
        .diptych {{ position:absolute; left:64px; right:64px; top:136px; height:676px; display:grid; grid-template-columns:1fr 1fr; gap:32px; }}
        .panel {{ border-radius:230px 230px 18px 18px; overflow:hidden; background:{palette.surface}; border:2px solid {palette.accent}; display:flex; flex-direction:column; min-height:0; }}
        .panel-img {{ flex:1; min-height:0; overflow:hidden; }}
        .panel-img img {{ width:100%; height:100%; object-fit:cover; display:block; }}
        .panel-cap {{ flex:0 0 auto; background:{palette.accent}; color:{accent_ink}; padding:16px 20px; text-align:center; font-family:"Space Mono", {meta_fam}; font-size:17px; letter-spacing:0.14em; text-transform:uppercase; }}
        .hl-zone {{ position:absolute; left:64px; right:64px; top:848px; height:360px; text-align:center; display:flex; align-items:center; justify-content:center; }}
        .hl {{ font-family:{disp_fam}; font-weight:{typo.display_weight}; font-size:{hl_sz}px; line-height:0.96; letter-spacing:{disp_track}; color:{palette.ink}; }}
        .hl-italic {{ font-family:{hl_italic_fam}; font-style:italic; }}
        .foot {{ position:absolute; left:64px; right:64px; bottom:52px; text-align:center; font-family:{meta_fam}; font-size:18px; color:{palette.muted_ink}; }}
        """
        body_html = f"""
        <div class="brand" data-role="brand">ARTFOLIO</div>
        <section class="diptych">
          <div class="panel"><div class="panel-img"><img src="{roi_list[0]}" alt="" /></div><div class="panel-cap" data-role="meta">STUDY I</div></div>
          <div class="panel"><div class="panel-img"><img src="{roi_list[1]}" alt="" /></div><div class="panel-cap" data-role="meta">STUDY II</div></div>
        </section>
        <section class="hl-zone"><h1 class="hl" data-role="headline" data-autofit="true" data-max-lines="3" data-min-px="58">{_format_italic_headline(hl)}</h1></section>
        <footer class="foot" data-role="meta">{_esc(credit)} · {_esc(museum_line)}</footer>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Artfolio Cover Lab - {_esc(comp.id)}</title>
  <style>
    {font_css}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 1080px;
      height: 1350px;
      overflow: hidden;
      background: {palette.ground};
      -webkit-font-smoothing: antialiased;
      text-rendering: geometricPrecision;
    }}
    .canvas {{
      position: relative;
      width: 1080px;
      height: 1350px;
      background: {palette.ground};
      color: {palette.ink};
      overflow: hidden;
    }}
    {tex_css}
    {body_css}
    {HEADLINE_TYPESETTING_CSS}
  </style>
</head>
<body>
  <main class="canvas">
    {body_html}
  </main>
  {_occlusion_probe_script()}
  {_autofit_script()}
</body>
</html>
"""
