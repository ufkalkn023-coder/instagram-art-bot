# Artfolio 1.0 user guide

Short operating guide for the local Artfolio carousel system. Every command below was run
during the Phase 10 audit (2026-12-07). Nothing here publishes to Instagram: publishing stays
paused until the owner re-enables it on purpose.

Run all commands from the repository root with the project virtualenv:

```bash
cd /Users/ufuk/Developer/instagram-art-bot-push
source .venv/bin/activate
```

## 1. Open the Studio

```bash
python scripts/studio.py --open
```

The Studio listens on `http://127.0.0.1:38145/` (loopback only). Useful flags:

- `--offline`: use cached museum images only (no downloads).
- `--queue-dir DIR`: where approved packages are queued locally (default `data/feed_queue`).
- `--r2`: also upload approved packages to the private R2 queue. Leave it off unless you
  are preparing a real release.

## 2. Produce carousels

### Manual (in the Studio)

- **Taslak Üret** creates a new draft from automatic topic rotation.
- **Konu Keşfi** lists topics; **Bu Konudan Üret** creates a draft for one topic.
- **Gemini metni kullan** asks Gemini for the cover headline and caption. Leave it off for a
  free template draft. Studio clicks are not covered by the production run budget (see 7).

### Automatic (slot production)

One slot (re-running the same slot is a no-op):

```bash
python scripts/run_production.py slot --per-day 4
```

Catch up every unfinished slot of a day, free templates only:

```bash
python scripts/run_production.py day --date 2026-12-08 --per-day 4 --all-slots
```

Same day with Gemini copy and a hard budget (example: at most 8 model calls, 0.20 USD):

```bash
python scripts/run_production.py day --date 2026-12-08 --per-day 4 --all-slots --use-model --max-model-calls 8 --run-cost-cap-usd 0.20 --cooldown-s 5
```

Isolated rehearsal that never touches real Studio data:

```bash
python scripts/run_production.py simulate --workspace /tmp/artfolio-sim --days 2 --per-day 4
```

Automatic runs never approve, queue or publish. Each package lands in the Studio as a draft
with one of these statuses (`production.editorial_status` in the manifest):

| Status | Meaning |
|---|---|
| `ready_for_review` | Passed technical and editorial QA with model copy |
| `awaiting_model` | Template copy; needs Gemini copy or a manual rewrite before release |
| `editorial_blocked` | Editorial QA found a real problem; fix or reject |
| `technical_failed` | Preflight failed (for example caption over 2,200 characters) |

## 3. Review a package

Open it in the Studio list. Check, in this order:

1. Every artwork belongs to the topic (period, place, subject).
2. The cover artwork and headline match the topic.
3. Credits: artist, title, date. Watch for "Studio", "workshop" or "attributed to".
4. The English caption: no em-dashes, no claims the slides do not show.
5. The Turkish control text (`caption_tr`): only a check text, it is not published.

`awaiting_model` packages are not ready to publish even when their QA score is high. Treat
them as drafts that need copy.

## 4. Replace or reorder an artwork

On the slide strip use **Değiştir** to swap one artwork for another candidate, the arrows to
reorder, and **✕** to remove one (a carousel keeps at least the minimum number of works).

## 5. Alternative covers

- **Alternatif Kapaklar** → **4 alternatif üret** renders four other cover designs; pick one
  with **Uygula**.
- **Sadece Kapağı Yenile** re-renders only the cover; **Önceki Kapağı Geri Al** restores the
  previous one.
- **Klasik kapağa geç** switches to the legacy cover renderer.

## 6. Edit the headline and caption

Edit **Başlık (EN)** and **Caption (EN)**, then **Başlık ve caption'ı kaydet**. **Sadece
Caption'ı Yenile** regenerates only the caption. Keep viewer copy in English, without
em-dashes, and within 2,200 characters (preflight rejects longer captions).

A hand-edited headline or caption marks the package "manual copy, re-validation required".
It counts as ready only when approval re-runs preflight and the editorial gate on the
edited text and both pass.

## 7. Feedback and approval

- **Kapak tasarımını beğendim / beğenmedim** records a cover vote for the Second Brain.
  **Kapak oyunu geri al** retracts it. Repeating the same vote does not add weight.
- **Reddet ve Yenisini Üret** rejects with a reason (Konu, Eser seçimi, Kapak tasarımı,
  Başlık, Caption, Bilgi doğruluğu, Diğer). Only "Kapak tasarımı" teaches the Second Brain a
  cover dislike.
- **R2 Kuyruğu İçin Onayla** approves the package. It is written to the local queue
  (`--queue-dir`) and to R2 only when the Studio was started with `--r2`. Approval adds one
  entry to `data/editorial_memory.json`. Approval does not publish.
- Publish gate: approval re-runs preflight and the editorial gate, then refuses (HTTP 422)
  any package that is `technical_failed`, `editorial_blocked` or `awaiting_model` (template
  copy with neither model copy nor hand-edited copy). Stored status labels are not trusted.
  Such a package never reaches the queue.

## 8. Model budget

- Models: cover headline `gemini-4-hydrogen`, caption `gemini-3.5-flash-lite`.
- Every model call in automatic production is logged to `data/production/model_usage.jsonl`
  (model, tokens in/out, latency, estimated cost).
- Limits in automatic production: 2 calls per package, a monthly estimated cap of 5 USD
  (code default in `src/model_usage.py`), plus the optional per-run caps
  `--max-model-calls` and `--run-cost-cap-usd`. A call is sent only if its worst case still
  fits. The only automatic retry: a caption the validator rejects gets one corrective
  `caption_retry` call that names the violated rules (its own allowance of 1 per package,
  still inside the run and monthly caps; added 2026-12-09). Transport errors and
  unparseable output are never retried.
- Measured in Phase 10: about 0.036 USD per carousel (headline about 0.034, caption about
  0.002) at paid-tier prices.
- Every other model call (Studio **Gemini metni kullan**, **Gemini ile incele**, caption
  regeneration, CLI tools) is also logged to the same ledger and counts against the same
  5 USD monthly cap. Studio uses 2 calls per package per action. `ARTFOLIO_MODEL_MONTHLY_CAP_USD`
  can lower the cap, never raise it.
- Before paying for copy, generation runs the caption-independent editorial checks (topic
  fit, cover fit, coherence, metadata, sources). If one fails, the model is skipped
  (`model_skipped_precheck`) because no copy could rescue the package.

## 9. Backup and recovery

The Phase 10 backup lives in
`/Users/ufuk/Developer/backups/artfolio-1.0-phase10-2026-12-07/` with its own `RESTORE.md`.
Restore was rehearsed in a scratch directory (checksums, clone, archive, database integrity
and a test subset all passed). To check a backup:

```bash
cd /Users/ufuk/Developer/backups/artfolio-1.0-phase10-2026-12-07 && shasum -a 256 -c MANIFEST.sha256
```

Secrets (`.env`, tokens) are never in the backup; recreate them by hand after a restore.
