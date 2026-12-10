# Artfolio Cover Lab — Second Brain Integration Report

## 1. Architecture (Zero Duplicate Memory Silos)

Rather than creating a disconnected memory system, `src/cover_lab/second_brain.py` (`CoverLabSecondBrain`) connects directly to Artfolio's existing knowledge and editorial memory infrastructure while keeping all experimental Cover Lab state cleanly isolated:

| Existing Artfolio System | Access Mode | How Cover Lab Uses It |
| --- | --- | --- |
| `.agents/skills/artfolio-continuous-learning/knowledge/preferences.json` | Read-only live recall | Enforces active preferences (`PREF-001` English viewer copy, `PREF-004` zero em-dashes, etc.) directly inside Creative Director & QA. |
| `data/editorial_memory.json` (`src/editorial_memory.py`) | Read-only live recall | Reads previously published artwork IDs to prevent cross-post artwork repetition. |
| `data/studio/packages/*/manifest.json` (`src/editorial_preference_suggestions.py` when present, or read-only manifest scan) | Read-only live recall | Surfaces recurring cover-related Studio review notes without altering Studio packages. |
| `data/cover_lab/second_brain_state.json` | Read/write isolated store | Persists Cover Lab likes, dislikes, favorites, 1–5 star ratings, feedback notes, approved rules, rejected patterns, recurring problem tags, and full creative brief metadata. |
| `data/cover_lab/cl_preference_proposal.json` | Opt-in proposal export | Non-destructive proposal artifact ready for explicit human review before any promotion into shared continuous-learning knowledge. |

## 2. Closed-Loop Influence (Verified, Not Cosmetic)

Every user action in Cover Lab Studio (`like`, `dislike`, `favorite`, `1..5` star rating, feedback note, or problem tag) immediately updates bounded preference weights (`[-0.65, +0.65]`) across:
- `family_weights`
- `composition_weights`
- `palette_weights`
- `typography_weights`
- `rejected_patterns` (e.g., repeated "too dark" / "crowded" feedback automatically penalizes dark grounds or crowded multi-crop layouts)

On the very next cover generation call, `CreativeDirector.direct(...)` consumes `PreferenceProfile` directly in its composition, palette, and typography ranking formulas and logs the exact applied weights inside `CreativeBrief.second_brain_influence`.

## 3. Verification

Closed-loop causality is verified in `tests/cover_lab/test_second_brain_feedback_loop.py`:
- Confirms reading active preferences from `.agents/skills/artfolio-continuous-learning/knowledge/preferences.json`.
- Confirms liking/favoriting a target design family & palette measurably boosts its Creative Director selection on subsequent runs.
- Confirms disliking a family/dark ground measurably shifts the Creative Director away from it on subsequent runs.
- Confirms state persistence across `CoverLabSecondBrain` restarts.
