# Artfolio autopilot

Owner decision, 2026-12-11. Topic choice, artwork choice, copy, cover, approval and
publishing run without manual steps. The owner receives only an end-of-day report. This
replaces the manual-only decision of 2026-12-07 and PREF-011 (now PREF-026). The decision
is logged in `data/editorial_memory.json` (`decisions`) and in `AGENTS.md` section 4.

## Parts

| Where | What | Code |
|---|---|---|
| Production Mac (launchd, 07:15 and 13:15) | When approved stock is under 7 days, produce up to 4 packages (target 10 days), run the autonomous gate, then approve (Studio publish gate, R2 queue sync) or reject | `scripts/autopilot.py run --apply`, `src/autopilot.py` |
| GitHub Actions (existing) | Daily publication in the daily_once window and auto re-arm | `instagram_bot.yml`, `auto_rearm_feed_schedule.yml` |
| GitHub Actions, 23:40 UTC | Daily report as a comment on the "Daily Feed report" issue, plus the publication brake | `feed_daily_report.yml`, `scripts/report_feed_daily.py` |

Topic order: the curated packages in `data/autopilot/curated/` go first (Barok 01). After
them come the series episodes in `data/series_catalog_en.json` rotation, three series at a
time (Barok, Renk, Goya first). The same series never appears twice in a row while
another topic is available.

## Autonomous gate (`src/autonomous_gate.py`)

A package is approved only when every check passes. A package that fails is rejected
(`origin=autopilot`) and never reaches the queue.

- **Existing checks.** The editorial quality gate (12 checks plus AI slop) has passed, the preflight has passed, and `caption_fact_check` finds no error. The copy comes from the model or is curated copy, and there is no approval blocker. `story_similarity` does not block.
- **Rights.** Each work has `rights_state=verified_open_usable`, is public domain, and has a CC0 or PDM licence. A non-commercial source (V&A, Mauritshuis) is never allowed. The queue claim also re-checks this (`src/feed_queue_rights.py`).
- **Text.** No em-dash, no dash used to separate sentences, and no numeric ranges in prose. No banned clichés. The museum credit keeps the original date and every "(?)". No 8-word run is copied from a research brief.
- **Image.**
  - The cover composition is contain-only (`ARTFOLIO_CONTAIN_ONLY=1`, `src/contain_policy.py`), and no inner design crops.
  - The cover artwork is not repeated inside.
  - The topic term appears in the cover headline, kicker or credit.
- **Repetition.** No work published in the last 90 days, and no work already in the queue.

Every attempt goes to `data/autopilot/state/gate_log.jsonl` (local). The pass rate and
rejection reasons go to R2 `feed-queue/v1/autopilot/production.json` and into the report.

## Safety brake

- **3 failed packages in a row**: the autopilot stops producing (`feed-queue/v1/autopilot/brake.json`). Publishing continues while the stock lasts.
- **2 report days in a row without a publication**: the report job engages the brake and pauses the Feed schedule. This is an operator pause, so auto re-arm never lifts it.
- **A curated package that cannot be built** stops the run. No other topic is produced in its place. Repeated failures engage the brake.
- **Silence**: the report warns when the autopilot has not run for 48 hours.

### Stop everything

```bash
python scripts/manage_feed_schedule.py status                         # shows the generation
python scripts/manage_feed_schedule.py pause --apply --expected-generation <N> --reason OWNER_STOP
launchctl bootout gui/$(id -u)/com.artfolio.autopilot                # production
```

### Release the brake after fixing the cause

```bash
python scripts/autopilot.py status
python scripts/autopilot.py release-brake --apply --reason "<what was fixed>"
# only if the report paused publishing:
python scripts/manage_feed_schedule.py enable-continuous --apply --expected-generation <N> \
  --approved-sha <main SHA> --cadence daily_once_utc1717 --evidence-ref <green CI run URL>
```

## Install on the production Mac

```bash
sed -e "s#__REPO__#$PWD#g" -e "s#__HOME__#$HOME#g" ops/launchd/com.artfolio.autopilot.plist \
  > ~/Library/LaunchAgents/com.artfolio.autopilot.plist
mkdir -p ~/Library/Logs/Artfolio
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.artfolio.autopilot.plist
python scripts/sync_research_briefs.py          # once, and after the archive changes
```

R2 credentials come from the Keychain `collector` profile, as Studio `--r2` does.

The model writes copy because the plist sets `ARTFOLIO_GEMINI_ENABLED=true`. The key is never
in the plist or the repository: each run reads it from the Keychain item
`com.artfolio.autopilot.GOOGLE_GEMINI_API_KEY` (account: your macOS user) into its own
process. The 5 USD monthly guard (`src/model_usage.py`) applies to every call. Add the key
once with:

```bash
security add-generic-password -a "$USER" -s com.artfolio.autopilot.GOOGLE_GEMINI_API_KEY -w
```

If the key is missing, the run continues without the model and only curated packages pass.

## Research briefs

`scripts/sync_research_briefs.py` copies the episode briefs (text only) from
`~/Developer/youtube-archive/briefs/` into `data/research_briefs/`. That folder is
git-ignored because the briefs quote video transcripts and the repository is public.

Brief excerpts reach the copy writer as `research_notes.video_research` with a
rewrite-only rule. They are a source of facts, never of sentences.

`scripts/import_series_catalog.py --apply` refreshes the series topics in the pool.

## Dry run

```bash
python scripts/autopilot.py simulate --days 7 --start 2026-12-11                # from the local queue snapshot
python scripts/autopilot.py simulate --days 7 --start 2026-12-11 --empty-queue
python scripts/report_feed_daily.py --sample --output /tmp/daily.md
```
