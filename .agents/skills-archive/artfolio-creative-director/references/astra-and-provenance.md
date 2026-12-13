# Astra Art Direction & Epistemic Storytelling Reference

## 1. Eight Astra Design Families (`DESIGN_TOKENS.json`)
| Astra ID | Visual Archetype | Default Surface | Serif / Sans | Border & Grid | Best Artworks & Formats |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `gallery` | Museum Salon Wall | `galleryIvory` (`#F4F2ED`) | Source Serif 4 / Source Sans 3 | Hairline mat + plaque | Balanced classical & 19th-c. easel works (`museum-gallery-experience`, `minimalist-art-presentation`) |
| `detail` | Dark Inspection Room | `obsidianSalon` (`#191614`) | Source Serif 4 / Source Sans 3 | Full-bleed + subtle scrim | High-res figurative & impasto details (`artwork-detail-discovery`, `brushstroke-and-texture-study`) |
| `duet` | Comparative Study | `galleryIvory` (`#F4F2ED`) | Newsreader / Inter | Architectural split rule | Pairings, before/after, light/dark contrasts (`artwork-comparison`, `visual-art-criticism`) |
| `poster` | Swiss Exhibition Poster | `warmPaper` (`#F6F1E8`) | Cinzel / Inter | Asymmetric Swiss grid | Graphic compositions, perspective, modernist/classical geometry (`composition-analysis`, `perspective-analysis`) |
| `archive` | Curatorial Dossier | `archiveParchment` (`#EAE2D3`) | Newsreader / Inter | Index-card rules + folio numbers | Handscrolls, provenance, historical context, artist bio (`archival-documentary`, `artist-biography`, `art-history-timeline`, `historical-context-documentary`) |
| `cinema` | Slow Cinema Tableau | `cinemaCharcoal` (`#111417`) | Source Serif 4 / Source Sans 3 | Edge-to-edge widescreen/9:16 | Chiaroscuro, nocturnes, dramatic landscapes (`cinematic-art-film`, `light-and-shadow-study`, `visual-poetry`) |
| `colors` | Chromatic Laboratory | `warmPaper` (`#F6F1E8`) | Source Serif 4 / Inter | OKLCH swatch index bar | Colorist works, broken brushwork, decorative arts (`color-study`, `artistic-technique-exploration`) |
| `typography` | Literary Art Essay | `galleryIvory` (`#F4F2ED`) | Newsreader / Source Sans 3 | Editorial column + pull-quote | Iconography, symbolism, critical essays (`editorial-motion-essay`, `symbolism-exploration`, `experimental-collage`) |

## 2. Epistemic Provenance Schema (`ClaimProvenance`)
```json
{
  "text": "Below the bare willow, a lone boatman rests his oar on pale water.",
  "claimType": "VISUAL_OBSERVATION",
  "sourceRef": "pixel-roi:boatman(0.56,0.68)",
  "confidence": 0.96
}
```
- **Rule 1:** Every Reel must include ≥1 `DOCUMENTED_FACT` (anchored to `canonicalId` museum record) and ≥2 `VISUAL_OBSERVATION` claims tied to verified `innerBounds` ROIs.
- **Rule 2:** `ART_HISTORICAL_CONTEXT` is allowed only when grounded in documented period/school/medium conventions (e.g., Yuan literati handscroll format, 17th-century Dutch `vanitas` still-life conventions) with explicit `sourceRef`.
- **Rule 3:** `EDITORIAL_INTERPRETATION` must use observational framing (*"Up close, the steep horizon compresses..."*), never fabricated biography or artist psychology.

## 3. Sample Usage & Test Scenario
- **Input:** `met_436575` (El Greco, *View of Toledo*, ca. 1599–1600).
- **Expected Creative Brief:** Selects `cinema` or `poster` depending on approach (`Cinematic` → `cinematic-art-film` on `cinemaCharcoal`; `Analytical` → `composition-analysis` on `warmPaper`), sets thesis around the electric diagonal ridge connecting Tagus gorge to Alcázar sky, and emits zero AI clichés.
