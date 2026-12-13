# Technical QA & 100-Point Visual Critic Specification

## 1. Visual Critic Sub-Score Signals
| Category | Max | Measurable Inputs |
| :--- | :---: | :--- |
| Creative Direction | 15 | Visual thesis specificity, format-to-artwork aspect fit, opening/closing coherence, zero AI-slop phrases |
| Visual Composition | 15 | Artwork viewport ratio (`>= 0.45` on artwork scenes), rule-of-thirds / negative-space balance, safe-zone margin breathing room |
| Motion Design | 15 | Smooth `d3-ease` curve compliance, overlay restraint, absence of frantic cuts (`>= 2.0s` scene floor) |
| Editorial Depth | 15 | 4-tier provenance completeness (`DOCUMENTED_FACT` + `VISUAL_OBSERVATION`), natural English conciseness (`<= 18` words/beat) |
| Camera Choreography | 10 | Move-to-hold ratio (`35%–75%` moving scenes), `maxSafeZoom` margin, `innerBounds` cleanliness |
| Typography | 10 | Pretext balanced line widths, `label >= 26px`, APCA `|Lc|` margin above minimum, serif/sans hierarchy |
| Visual Originality | 10 | 30/60/90 diversity score across format, Astra family, palette, opening scene, and camera signature |
| Editing & Rhythm | 5 | Scene duration progression (hook -> exploration -> slower closing tableau), transition harmony |
| Technical Quality | 5 | Bitrate/CRF cleanliness, `bt709` compliance, zero decode warnings, contact-sheet frame sharpness |

## 2. Calibration Loop (`studio-calibration.json`)
Artfolio Studio exports user ratings (`liked`, `disliked`, `notes`, `reelId`, `formatId`, `astraFamily`). `loadCriticCalibration()` applies bounded `±4 pt` prior adjustments and passes disliked anti-notes as negative constraints into `CreativeDirectionEngine`.
