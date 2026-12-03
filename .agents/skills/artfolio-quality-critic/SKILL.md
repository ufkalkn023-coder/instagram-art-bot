---
name: artfolio-quality-critic
description: >-
  Run Artfolio V3's dual-gate Quality Assurance: deterministic Technical QA (codec, bt709, decode, safe-zone, APCA, artifact leak, intentional vs frozen frames) and 100-point Visual Critic evaluation with human-calibrated bounded auto-repair. Use before approving any rendered Reel or still.
---

# Artfolio Quality Assurance & Visual Critic (V3)

Communicate with the user in Turkish; emit structured JSON + Markdown QA reports.

## 1. Trigger & Scope
Activate after planning (pre-render static audit) and after every Remotion render (`MP4` + `QC stills`) before marking any Reel, comparative prototype, or batch item complete.

## 2. Gate A — Deterministic Technical QA (`src/v3/technical-qa.ts`)
Hard pass/fail checks (any failure blocks approval):
1. **Stream & Container:** `1080×1920`, `30 fps` (`±0.01`), `h264`, `yuv420p`, `bt709` color space, silent-by-default (`audio: none` unless explicitly requested), sane duration (`12–55s`), `SHA-256` recorded.
2. **Full Decode & Frame Integrity:** `ffmpeg -v error -xerror -i <mp4> -f null -` passes with zero decode errors; zero unintended black frames (`Y_avg < 6` outside dark fade bounds); frozen-frame detector cross-checks scene `camera.technique === "static-tableau"` so intentional contemplative holds pass while accidental stuck renders fail.
3. **Layout, Type & Safe Zone:** `0` text bounding boxes outside `top:110, right:115, bottom:260, left:70`; `0` mid-word breaks; `label >= 26px`; APCA `|Lc|` above role threshold; all self-hosted fonts & cleaned image derivatives loaded.
4. **Artwork Border & Determinism:** `innerBounds` enforced (`0` grayscale calibration-bar leakage); identical `inputProps` produce identical frame metrics; `dHash` checked against duplicate archive.

## 3. Gate B — 100-Point Visual Critic (`src/v3/visual-critic.ts`)
Weighted rubric (heuristic + measurable multi-frame visual/editorial signals — **explicitly documented as a calibratable studio rubric, never absolute aesthetic truth**):
- Creative Direction (`15`) · Visual Composition (`15`) · Motion Design (`15`) · Editorial Depth & Provenance (`15`) · Camera Choreography (`10`) · Typography (`10`) · Visual Originality (`10`) · Editing & Rhythm (`5`) · Technical Quality (`5`) = **100 pts**.
- **Thresholds:** Standard approval `>= 85`, Premium showcase `>= 90`.
- **Human Calibration:** Reads exported `studio-calibration.json` (Like/Dislike/Notes from Artfolio Studio UI) to adjust format/family/tempo preference weights.
- **Bounded Auto-Repair:** If score `< 85` or Technical QA soft-warns, execute **at most 2 targeted parameter repairs** (e.g., step down font scale, widen scrim contrast, swap overcrowded camera move to `static-tableau`, switch Astra palette). If still `< 85` after 2 retries, **reject cleanly and log reason** — never loop infinitely!

## 4. Runtime Transfer & Test Scenario
- **Runtime target:** `src/v3/technical-qa.ts`, `src/v3/visual-critic.ts`, `scripts/v3-produce.ts`.
- **Test Scenario:** Inject a synthetic `19px` low-contrast caption and un-trimmed `met_41468` calibration bar → Technical QA fails deterministically and Visual Critic triggers auto-repair to `26px` high-APCA + `innerBounds` crop, re-verifying above `85/100`.
