---
name: artfolio-template-diversity
description: >-
  Select optimal V3 Reels formats (20 formats), sequence modular scenes (25 scene types), and enforce 30/60/90-video visual and curatorial diversity with perceptual-hash deduplication. Use when choosing formats, building dynamic scene sequences, or auditing feed variety.
---

# Artfolio Template Selector, Scene Sequencer & Diversity Engine (V3)

Communicate with the user in Turkish; keep all format titles, scene labels, and viewer text in natural English.

## 1. Trigger & Scope
Activate whenever selecting a Reel format (`ReelsFormatId`), assembling a dynamic scene sequence (`SceneTypeId[]`), planning a multi-video batch, or checking similarity against prior Reels (`30 / 60 / 90` history windows).

## 2. Twenty Professional Reels Formats (`ReelsFormatId`)
1. `cinematic-art-film` · 2. `editorial-motion-essay` · 3. `museum-gallery-experience` · 4. `artwork-detail-discovery` · 5. `composition-analysis` · 6. `color-study` · 7. `light-and-shadow-study` · 8. `artist-biography` · 9. `archival-documentary` · 10. `symbolism-exploration` · 11. `artwork-comparison` · 12. `art-history-timeline` · 13. `experimental-collage` · 14. `visual-poetry` · 15. `minimalist-art-presentation` · 16. `brushstroke-and-texture-study` · 17. `perspective-analysis` · 18. `artistic-technique-exploration` · 19. `historical-context-documentary` · 20. `visual-art-criticism`.

## 3. Twenty-Five Modular Scene Types (`SceneTypeId`)
`full-artwork`, `macro-detail`, `cinematic-reveal`, `slow-observation`, `museum-label`, `editorial-split`, `gallery-wall`, `archival-photograph`, `historical-document`, `artist-portrait`, `timeline`, `dual-artwork-comparison`, `composition-diagram`, `perspective-guide`, `symbolism-annotation`, `color-palette`, `typography-interlude`, `masked-reveal`, `layered-collage`, `texture-study`, `visual-contrast`, `light-and-shadow`, `negative-space`, `depth-2.5d`, `closing-tableau`.
See [references/formats-20-and-scenes-25.md](./references/formats-20-and-scenes-25.md) for eligibility rules and dynamic sequencing grammar.

## 4. Sliding-Window Diversity Rules (30 / 60 / 90 Videos)
`src/v3/diversity-engine.ts` tracks 17 dimensions across rolling windows:
- **Hard Exclusions:** Same `canonicalId` within `90` Reels; perceptual `dHash` Hamming distance `<= 6` (catches cross-museum duplicate copies); identical `(formatId, astraFamily, sceneSignature)` within `12` Reels; same `formatId` twice in `4` consecutive Reels; same `astraFamily` twice in `3` consecutive Reels; dark background (`cinemaCharcoal` / `obsidianSalon`) more than `2` times in a row (protects the 3-column Instagram profile grid!).
- **Soft Penalties (30 / 60 / 90):** Artist frequency, art movement/century, museum source, font pairing, opening scene type, closing mode, primary camera family, transition family, and editorial theme.

## 5. Banned Anti-Patterns
- Hardcoding every Reel to `why-this-works` (`68%` V2 monoculture) or `three-details`.
- Repeating the exact same 6-scene skeleton with only swapped hex colors.
- Allowing a monochrome dark grid wall on `@artfolio.db`.

## 6. Runtime Transfer & Test Scenario
- **Runtime target:** `src/v3/formats.ts`, `src/v3/diversity-engine.ts`, `src/v3/scenes/index.tsx`.
- **Test Scenario:** Simulate a 30-Reel schedule across local assets: verify `>= 12` distinct formats, all `8` Astra families used, `0` adjacent format/family repeats, and automatic rejection of a re-encoded duplicate image via `dHash`.
