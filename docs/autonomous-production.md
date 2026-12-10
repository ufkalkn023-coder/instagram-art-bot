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

4 slots a day by default (`--per-day 4`, same slot boundaries as
`auto_generate_carousel.yml`, whose schedule is disabled since the 1.0 closure; it runs
only by manual dispatch), up to 6 (`--per-day 6`). `day` is a catch-up command: it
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

## Phase 9: image cache, model guard and resources

### Image cache (existing `<canonical_id>.jpg` cache, no new archive)

`src/image_cache_policy.py` adds policy around `museum_pool.download_verified_image_with_reason`:

| Concern | Behaviour |
| --- | --- |
| Repeated failures | `_fetch_failures.json` in the cache dir remembers a failed URL: permanent (403/404/410, invalid or too small image) for 14 days, transient (429/5xx/522, timeouts) for 6 hours. The URL is not requested again in that window. |
| Museum outage | Per-host circuit: 3 consecutive transient failures skip that host for 10 minutes (the Phase 8 Cleveland 522/ReadTimeout pattern cost 20 s per image). Other museums are unaffected. |
| Politeness | At most 2 concurrent requests and 0.5 s between requests per host; `Retry-After` is honoured. One retry only for 429/503 with `Retry-After` of 5 s or less; 522/524 are not retried. Access restrictions are never bypassed. |
| Timeouts | 6 s connect, 20 s read, 45 s total per image, 80 MB size cap (streamed). |
| Parallelism | The planned primary works of a carousel are prefetched with up to 4 workers (still 2 per host). Fallbacks are only fetched when needed. |
| Resolution | New downloads are stored at most 2800 px on the long side (the same ceiling Cover Lab uses); render loaders decode JPEGs at that size (`load_working_rgb`). Existing cached files are not modified. |
| Integrity | Corrupt or invalid cached files move to `_quarantine/` with a reason file instead of being deleted. |
| Provenance | `<id>.meta.json` next to each new image: canonical id, image URL, source URL, museum, licence, rights status, size, sha256, fetch time. |
| Disk | Soft limit `ARTFOLIO_IMAGE_CACHE_SOFT_LIMIT_GB` (default 4): above it prefetch stops; the 2 GB free-disk guard still stops a run. Nothing is deleted automatically. |

No bulk download and no prefetch of future topics: the next slot's topic depends on the
outcome of the current one, so speculative downloads would mostly fetch unused images.

### Model layer

Two model calls per carousel when `--use-model` is set: cover headline
(`config.COVER_HEADLINE_GEMINI_MODEL`, multimodal with up to 6 previews of 512 px) and
caption (`carousel_copy.CAPTION_GEMINI_MODEL`). Everything else (topic choice, search,
relevance, design choice, rendering, QA) is deterministic.

`src/model_usage.py` guards both calls inside autonomous runs:

* at most 2 calls per package (`max_model_calls_per_package`), never an automatic retry;
* a quota, timeout or unavailable error opens a circuit for the rest of the run, so later
  slots skip the model instead of sending the same failing request again;
* a monthly estimated-cost cap (`monthly_model_cost_cap_usd`, default 5 USD) read from
  `data/production/model_usage.jsonl`;
* every call or skip is logged with model, purpose, input/output tokens from
  `usage_metadata`, latency and estimated cost; packages carry a `production.model_usage`
  summary. A skipped or failed model call always leaves the package `awaiting_model`.

Note (2026-12-07): `gemini-2.5-flash` (caption model) was shut down on 2026-12-01 and its
requests route to `gemini-3.5-flash-lite`. Changing the configured model needs owner approval.

Note (2026-12-09): `gemini-2.5-flash-lite` returns 404 NOT_FOUND ("no longer available to new
users"). `model_usage.MODEL_AVAILABILITY` records observed availability separately from
prices: `resolve_model` maps an unavailable model to its defined fallback
(`gemini-3.5-flash-lite`) or raises `ModelUnavailableError`, and `cheapest_available_model`
never returns an unavailable, routed or unconfirmed-price model. The 2.5-flash-lite price row
stays only to price historical ledger rows; it was not re-checked after the 404.

### Resources

After every slot the producer closes the Cover Lab browser
(`release_render_resources`); it relaunches lazily on the next render.
