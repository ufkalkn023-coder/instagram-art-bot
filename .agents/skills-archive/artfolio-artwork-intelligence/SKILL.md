---
name: artfolio-artwork-intelligence
description: >-
  Analyze museum artwork images prior to Remotion planning or rendering: detect grayscale calibration bars, outer wooden frames, and scanner borders, compute safe inner artwork bounds, extract deterministic ROI/saliency candidates, OKLCH palettes, light/shadow contrast, composition geometry, and perceptual hashes.
---

# Artfolio Artwork Intelligence (V3)

## 1. Trigger & Scope
Activate whenever a new or cached artwork enters V3 planning, cropping, comparison, or QA. Never zoom randomly on raw museum files without running `src/v3/artwork-intelligence.ts`.

## 2. Core Principles & Non-Destructive Safety
1. **Never mutate original files:** Master images in `public/reel-assets/` or `output/reel-handoffs/assets/` remain untouched. Derived working masters (`<= 3240px` long edge) and trimmed derivatives live in `public/v3-derived/` or `output/v3/cache/`.
2. **Border & Calibration-Chart Hygiene:** Detect bottom/side museum color-calibration bars (e.g., `met_41468` grayscale target strip), dark scanner margins, and outer photographed frames (`met_435867`). Emit `innerArtworkBounds` (`{x, y, width, height}` normalized `[0, 1]`) + `trimConfidence` (`0–1`).
3. **Fail-Safe Fallback:** If `trimConfidence < 0.65` or trimmed area `< 0.70` of source, preserve full artwork bounds (`{0, 0, 1, 1}`) and flag `borderAdvisory` instead of risking cropping into painted content.
4. **Separate Algorithmic Salience from Art-Historical Meaning:** `smartcrop` + gradient/entropy/skin-tone scoring identifies *visually dense* candidates (`algorithmicCandidates[]`); Creative Direction / museum metadata assigns *curatorial meaning*.

## 3. Extracted Features (`ArtworkIntelligenceReport`)
- **Geometry & Fidelity:** `width`, `height`, `aspectRatio`, `orientation` (`portrait` | `landscape` | `panorama` | `square`), `maxSafeZoom` (capped by effective DPI so low-res details are never pixelated).
- **Cleaned Inner Bounds:** `innerBounds`, `detectedArtifacts` (`color-bar`, `outer-frame`, `matte-margin`), `trimConfidence`.
- **Spatial & Tonal Map:** Foreground/midground/background luminance thirds, `lightShadowProfile` (`chiaroscuro` | `high-key` | `balanced` | `low-contrast`), `textureIndex` (high-frequency brushstroke energy), `negativeSpaceRatio`, `symmetryScore`, dominant diagonal/horizon composition lines.
- **Color & Contrast (`node-vibrant` + `culori` + `apca-w3`):** 6-swatch OKLCH/hex palette, Adaptive Backdrop suggestion, and verified ink contrast (`Lc`).
- **Perceptual Hash:** 64-bit `dHash` + `aHash` hex fingerprint for cross-museum duplicate blocking.

## 4. Runtime Transfer & Test Scenarios
- **Runtime target:** `src/v3/artwork-intelligence.ts` (`npm run v3:analyze -- <id>`).
- **Test Scenarios:**
  1. `met_41468` (*Fisherman*): detects bottom grayscale calibration bar and excludes it from `innerBounds` and all `focalCandidates`.
  2. Low-resolution input (`1200×900`): caps `maxSafeZoom <= 1.35` so macro scenes degrade gracefully to overview/split rather than blurry upscaling.
