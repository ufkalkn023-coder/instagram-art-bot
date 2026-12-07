# Autonomous carousel production (Phase 8)

One scheduled slot produces at most one Studio draft through the existing Studio
pipeline. Nothing is approved, queued or published without the owner clicking
**Approve** in the Studio.

## Flow

```
scripts/run_production.py (slot | day | simulate)
  -> src/autonomous_production.AutonomousProducer
       topic choice (rank_topics over data/curatorial_topic_pool.json)
       -> CarouselStudioService.generate_drafts(topic_id=...)   # scripts/studio.py generator
            research context -> artwork candidates -> curatorial selection
            -> headline -> Cover Lab cover -> inner slides -> EN caption + TR control text
            -> technical QA (preflight) -> editorial QA
       -> production record on the manifest (stages, timings, fallbacks, readiness)
  -> Studio review queue (status "draft", review_required = true)
```

## Readiness (manifest `production.editorial_status`)

| Status | Meaning |
| --- | --- |
| `ready_for_review` | Technical QA, editorial QA and research passed; caption written by the model. |
| `awaiting_model` | Everything passed but the caption is a deterministic template (model disabled, unavailable, over quota or its output was rejected). |
| `needs_research` | Too few sourced research facts for the selected works. |
| `editorial_blocked` | Editorial QA failed. |
| `technical_failed` | Preflight failed. |

Every status still needs explicit approval. Fallbacks are listed in
`production.fallback_reasons`; failed topic attempts in `production.failed_attempts`.

## Idempotency and recovery

* Ledger: `data/production/runs/<date>-slot<N>.json`. A completed or failed slot is never
  re-run (use `--retry-failed` for a failed one).
* Interrupted after the package was written: the next call only finishes bookkeeping.
  Interrupted earlier: the slot resumes with the topics it has not tried yet.
* At most `max_topic_attempts` (3) topics per slot; topics that fail are skipped for 14
  days. One run at a time (`data/production/.production.lock`, stale locks are taken over).
* A run stops before rendering when free disk is below 2 GB.

## Schedule

4 slots a day by default (`--per-day 4`, same slot boundaries as the existing
`auto_generate_carousel.yml`), up to 6 (`--per-day 6`). `day` is a catch-up command: it
runs every slot of the day up to the current hour that has not completed, sequentially,
with a cooldown between renders. No scheduler is installed by this repository; wiring
`run_production.py day` to launchd or cron is a separate, approved step.

```bash
python scripts/run_production.py day --per-day 4
python scripts/run_production.py simulate --workspace /tmp/artfolio-sim --days 4 --per-day 4
```

## Feedback routing (Studio)

| Studio action | Manifest | Second Brain (origin=user) | editorial_memory.json |
| --- | --- | --- | --- |
| Approve | `review_decision` | nothing (approval is not a cover like) | one entry per package |
| Reject with reasons | `review_decision` (+ reasons, note) | dislike only if reasons include `cover_design` | removes that package's entry |
| Cover like / dislike / retract | `cover_feedback` | vote, or retraction | nothing |
| Edit headline / caption | `user_edits` | nothing | nothing |

Retracting a vote removes its weights and every rule that only that feedback supported;
rules supported by other feedback, defaults and manual rules stay.
