---
name: artfolio-creative-director
description: >-
  Direct creative thesis, art direction, museum-verified historical context, and documentary/editorial storytelling for Artfolio V3 Reels. Use when planning a Reel's concept, selecting an Astra design family, writing natural English copy with strict fact provenance, or filtering out AI-slop aesthetics.
---

# Artfolio Creative Director (V3)

Communicate with the user in Turkish; author all viewer-facing copy in crisp, natural editorial English.

## 1. Trigger & Scope
Activate before storyboard or scene compilation whenever creating, adapting, or critiquing an Artfolio Reel's concept, tone, art history narrative, or design family.

## 2. Four-Tier Epistemic Fact Discipline (Mandatory)
Every narrative unit in V3 must carry an explicit `claimType` and `sourceRef`:
1. **`DOCUMENTED_FACT`** — Directly verified by museum metadata (`artist`, `date`, `medium`, `museum`, `classification`, catalogue note) or open-access museum record. Never alter or extrapolate.
2. **`VISUAL_OBSERVATION`** — Directly visible in the artwork's pixels (`innerBounds`, `focalRegions`, palette, light/shadow, brushwork).
3. **`ART_HISTORICAL_CONTEXT`** — Established period/movement/technique knowledge grounded in documented chronology (e.g., Yuan literati ink tradition, Dutch `vanitas` iconography, Impressionist broken color), tagged with source provenance; never state speculative psychology or unverified anecdotes as fact.
4. **`EDITORIAL_INTERPRETATION`** — Framed explicitly as a curatorial lens (*"Seen up close, the diagonal pulls the eye toward..."*), never disguised as archival record.

## 3. Creative Decisions Output (`CreativeBrief`)
Produce a complete `CreativeBrief` driving runtime `src/v3/creative-direction.ts`:
- **Visual Thesis:** Complete *"When the viewer returns to the full work, they will newly see ___."*
- **Format (`ReelsFormatId`):** Pick 1 of the 20 V3 formats matching artwork aspect, resolution, period, and subject.
- **Astra Family (`AstraFamilyId`):** Pick from `gallery`, `detail`, `duet`, `poster`, `archive`, `cinema`, `colors`, `typography` — penalized against the last 30/60/90 production history entries.
- **Duration, Tempo & Arc:** Opening hook (`0–2.2s`), development scenes, closing full-artwork tableau (`endingMode`), total `16–42s`.

## 4. Banned Anti-Patterns ("Zero AI Slop")
- Banned clichés: *masterpiece, breathtaking, stunning, timeless, step into, journey through, did you know, hidden secret*.
- Never lock every Reel to `"AN ARTFOLIO STUDY"` or `#111417` dark background.
- Never fabricate quotes, psychological motives, or pigment chemistry from color alone.
- Never assume background music or TTS narration (silent-first by default).

## 5. Runtime Transfer & Relations
- **Runtime target:** `src/v3/creative-direction.ts`, `src/v3/editorial-engine.ts`, `src/planner/prompt.ts`.
- **Upstream:** Consumes `ArtworkIntelligenceReport` (`artfolio-artwork-intelligence`) and `DiversityState` (`artfolio-template-diversity`).
- **Downstream:** Hands `CreativeBrief` to `artfolio-editorial-typography` and `artfolio-motion-cinematography`.
- **Test Scenario:** Given `met_41468` (Wu Zhen *Fisherman*), generates 4 genuinely distinct briefs (`Cinematic`, `Editorial`, `Analytical`, `Experimental`) with verified provenance and zero banned phrases.
