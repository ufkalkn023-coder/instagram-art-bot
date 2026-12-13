# Artifact Trimming & Saliency Reference

## 1. Museum Photographic Artifact Rules (`innerBounds`)
Museum open-access JPEGs frequently include non-artwork regions:
1. **Grayscale / Color Calibration Bars** (e.g., `met_41468` Wu Zhen *Fisherman* bottom edge): low-chroma (`OKLCH C < 0.035`) horizontal or vertical bands containing discrete stepped luminance patches or scanner borders.
2. **Outer Wooden / Gilded Picture Frames** (e.g., `met_435867` Cézanne *Bathers*): uniform high-texture perimeter bands separated by a sharp straight luminance/edge discontinuity along all 4 sides.
3. **Archival Paper / Scanner Margins:** uniform near-white or near-black outer gutters.

### Safe Auto-Trim Contract
- Compute normalized `innerBounds = { x, y, width, height }` inside `[0, 1]`.
- Compute `trimConfidence` in `[0, 1]`.
- **Threshold:** Apply `innerBounds` automatically **only** when `trimConfidence >= 0.65` and the trimmed area removes `< 28%` of total image area. Otherwise fall back to `{ x: 0, y: 0, width: 1, height: 1 }` and flag `manualReviewSuggested: true`.
- Never overwrite raw `public/reel-assets/*.jpg`; save cleaned working derivatives (`<= 3240px` longest edge) to `public/v3-derived/<id>-clean.jpg`.

## 2. Algorithmic Saliency vs. Art-Historical Importance
- `saliencyCandidates[]` measures pixel-level gradient energy, local contrast, warmth/skin cues, and compositional intersections.
- **Limitation:** Algorithmic saliency can miss quiet conceptual anchors (e.g., an empty ink expanse in Yuan landscape painting or a tiny `memento mori` insect in shadow). `CreativeDirectionEngine` must combine `saliencyCandidates` with `negativeSpaceRegions` and curatorial `detailOverrides`.
