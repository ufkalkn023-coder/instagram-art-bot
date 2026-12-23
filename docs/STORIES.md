# Instagram Stories on request

`scripts/story.py` turns one publish-ready library work into a 1080x1920 Story and posts it after
the owner approves the image. A month of them can be planned, see "Scheduled Stories".

| Command | What it does | Leaves this Mac |
|---|---|---|
| `find <words>` | Searches title and artist, accents ignored | No |
| `render <work id>` | Writes `output/stories/<work id>.jpg` and prints its `confirm` code | No, except a museum image download when the work is not cached |
| `publish <work id> --confirm <code>` | Posts that exact image once | Yes |
| `status` | Settles attempts with an unknown outcome, lists the live Stories | Reads only |

Rules:

- **Design (owner decision 2026-12-19):** the whole work on a flat ground taken from its own
  colour. Never cropped, never enlarged. The ground is lighter when the work has dark edges. The
  label starts at the work's left edge; the top 250 px and bottom 340 px stay free of text.
- **Approval:** show the owner the draft and wait for a yes in the conversation for that image.
  The code comes from the file's hash, so a changed draft needs a new approval.
- **Apart from the Feed:** files are staged under `stories/`, never under `images/publications/`,
  where an unknown object makes the Feed stop. The publication history is neither read nor
  written, so a Story does not use up a work for the Feed.
- **One attempt:** every attempt is recorded in `data/stories/ledger.jsonl` (local, not in git)
  before the publish call. An unknown outcome blocks that work until `status` settles it. A work
  that was already a Story needs `--again`.

Meta's limits: no music, link, poll or location stickers through the API; post from the phone when
a Story needs one. Credentials come from the Keychain `collector` profile.

## Scheduled Stories

`scripts/story_schedule.py` stores one approved plan and `.github/workflows/instagram_stories.yml`
posts it. The hourly `feed-tick` from the Cloudflare Worker (:35) and the Mac (:25) starts it, so a
Story goes out within about 35 minutes after its time and the Mac can be off.

1. A plan is a folder with `plan.json` (a list of `id`, `at` with UTC offset, `sha256`, `title`)
   and one `<id>.jpg` per Story. `code <plan.json>` checks it and prints the approval code.
2. After the owner approves the plan: `upload <plan.json> --confirm <code>`. It stores the images
   and the plan in the private state bucket under `stories/`; a new upload replaces the plan.
3. Turn posting on or off:

```bash
gh variable set ARTFOLIO_STORY_SCHEDULE_ENABLED --body true
gh variable delete ARTFOLIO_STORY_SCHEDULE_ENABLED
```

`status` lists what was posted, missed or failed and what is next. `run --dry-run --now <time>`
shows what a run would post at that time.

- **Never twice:** right before the publish call a run creates `stories/results/<time>.json`
  (create-only). Whoever finds it there does not post. A failed or unknown Story is not retried.
- **Never in a burst:** one Story per run, and a Story more than 3 hours late is skipped.
- **Only the approved image:** its bytes must match the hash in the plan.

## Metrics

Meta drops a Story's metrics after about 24 hours. After every hourly run the same workflow calls
`scripts/story_schedule.py insights`, which reads every live Story, planned or posted by hand, and
keeps its last reading in the private state bucket under `stories/insights/`. An empty or refused
reading never replaces stored numbers.

- **Apart from publishing:** a separate step after it, with the Insights token
  (`INSTAGRAM_INSIGHTS_ACCESS_TOKEN`), that cannot fail the job.
- **Fewer than five viewers:** Meta refuses the numbers. The record says `too_few_viewers`, and the
  workflow log does not, because it is public.
- **Replies:** Meta returns 0 for Stories created in Europe or Japan, so the report leaves them out.
- **Off with the schedule:** the step belongs to the scheduled job, so without
  `ARTFOLIO_STORY_SCHEDULE_ENABLED` no Story is measured, a hand-posted one included.
- **Report:** the "Story" lines of the daily report (`docs/AUTOPILOT.md`, "Reach lines").

## Highlights

The Graph API cannot add a Story to a highlight, so the owner does it by hand from the Story
archive. `scripts/story_highlights.py` only decides which highlight each Story belongs to. It runs
on the production Mac, where the artwork library is, and never posts.

| Command | What it does |
|---|---|
| `--dry-run <plan.json>` | Prints the target of every planned Story; stores nothing |
| `--sync [<plan.json>]` | Classifies the plan and any Story without a target, and adds Stories posted with `scripts/story.py`. Run it after each `story_schedule.py upload` |
| `--sync --reclassify` | Applies changed rules to existing records; the highlighted mark stays |
| `--mark-highlighted <work id> ...` | Records that the owner added them; `all` means the last 7 days |

- **Rules:** `data/story_highlights.json`, read top to bottom; the first category with strong
  evidence wins (`high`). Weak evidence or too little metadata gives `More` with `low`, which the
  report shows as "kontrol et". No model is used. `19th Century` is a period (1800 to 1900, any
  region) and comes last, so a Japanese print of 1850 stays in `East Asian`.
- **Record:** the fields `title`, `highlight_target`, `highlight_confidence`, `highlight_reason`,
  `highlighted` and `highlighted_at` are added to the Story's own `stories/results/<time>.json`.
  Older records have none of them: the daily report and `--sync` fill them in, which is also the
  migration. Answers wait in `stories/highlight_targets.json` because the report runs on GitHub,
  without the library.
- **Report:** at most six lines at the end of the daily report, plus the week's unmarked Stories on
  Sundays. A failure there is one line and never affects the report, the brake or publishing.
  `archive_reminder` in the config turns the first-week reminder off.
