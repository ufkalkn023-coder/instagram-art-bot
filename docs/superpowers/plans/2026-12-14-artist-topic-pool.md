# Artist Topic Pool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Open an artist topic for every artist with enough clean library works (no YouTube requirement), let artist topics return after 90 days, give the spec writer a small sourced research step, and measure the approval rate on 14 new artist topics.

**Architecture:** Topic proposals reuse `src/library_clusters.py` with the archive-video threshold at 0. Artist topic return is a new timestamp map in the autopilot rotation state, read by `used_topics`. The spec writer gains a `sources` field that the code floor validates and the Opus review checks claim by claim.

**Tech Stack:** Python 3.10, pytest, SQLite, `claude` CLI 2.1.337 (`-p --model opus --effort medium`, subscription auth, never `--bare`).

**Spec:** `docs/superpowers/specs/2026-12-14-claude-spec-writer-design.md` (section "Addendum 2026-12-14: artist topic pool").

## Global Constraints

- Branch `feat/claude-spec-writer` in `.worktrees/claude-spec-writer`; nothing is merged, pushed or queued.
- The production data under `/Users/ufuk/Developer/instagram-art-bot-push/data` is read-only. Coverage for new topics goes to a scratch overlay, not to `data/autopilot/state/library_coverage.json`.
- `MIN_CLUSTER_WORKS` stays 8; `MIN_ARCHIVE_VIDEOS` becomes 0.
- Artist return window: 90 days, `artist_focus` topics only.
- Viewer copy: English, zero em dashes.
- Run the tests with `/Users/ufuk/Developer/instagram-art-bot-push/.venv/bin/python -m pytest`.

## Review Focus

- A legacy `done` artist topic with no timestamp must stay used (no surprise return of every old topic). Pinned in Task 2.
- A spec with a `sources` entry that has no URL, or a URL that is not http(s), fails the code floor. Pinned in Task 3.
- Name cleaning must keep "workshop of", "follower of", "unknown" and place names out of new topics. Already covered by the existing `clean_artist` tests; Task 1 adds one proposal-level test.
- A new topic ID that already exists in the pool is not added twice. Pinned in Task 1.
- The proposer with `--limit` unset adds every eligible cluster, not 12. Pinned in Task 1.

---

### Task 1: Propose artist topics without the archive requirement

**Files:**
- Modify: `src/library_clusters.py` (`MIN_ARCHIVE_VIDEOS = 0`; `build_cluster_topic` description no longer mentions the archive)
- Modify: `scripts/propose_library_topics.py` (`--limit` default `None` = no limit; `propose_topics(..., limit=None)` accepted)
- Test: `tests/test_library_first_autopilot.py`

**Interfaces:**
- Produces: `propose_topics(clusters, depth_fn, pool, *, min_videos: int = 0, limit: int | None = None)`, same return triple.

- [ ] **Step 1: Write the failing tests**

```python
def test_clusters_without_archive_videos_are_proposed():
    clusters = [{"key": "zorn", "artist": "Anders Zorn", "works": 12}]
    new, _, rows = propose_topics(clusters, lambda a, k: {"videos": 0, "sources": []}, [])
    assert [t["topic_id"] for t in new] == ["library_artist_anders_zorn"]
    assert "archive" not in new[0]["description_en"].lower()

def test_no_limit_by_default_and_no_duplicate_ids():
    clusters = [{"key": f"a{i}", "artist": f"Painter A{i}", "works": 9} for i in range(20)]
    pool = [{"topic_id": "library_artist_painter_a3"}]
    new, _, rows = propose_topics(clusters, lambda a, k: {"videos": 0, "sources": []}, pool)
    assert len(new) == 19
    assert "library_artist_painter_a3" not in {t["topic_id"] for t in new}

def test_workshop_and_unknown_names_make_no_topic():
    rows = [{"artist": n} for n in ["Workshop of Rubens"] * 9 + ["Unknown"] * 9 + ["Japan"] * 9]
    assert artist_clusters(rows) == []
```

- [ ] **Step 2: Run them and see them fail**

Run: `pytest tests/test_library_first_autopilot.py -k "archive_videos or no_limit or workshop" -v`
Expected: the first two FAIL (archive_too_thin; limit 12), the third may already pass.

- [ ] **Step 3: Implement.** In `propose_topics`, `limit=None` means no cap (`limit is not None and len(topics) >= limit`). Update the two existing tests that pass `min_videos=2` only if they now fail for the default change.

- [ ] **Step 4: Run the file**

Run: `pytest tests/test_library_first_autopilot.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** `feat(topics): propose artist topics without the archive video requirement`

### Task 2: Artist topics return after 90 days

**Files:**
- Modify: `src/autopilot.py` (`ARTIST_RETURN_DAYS = 90`; `_accept` writes `state.setdefault("artist_done_at", {})[topic_id] = iso(now)` when `topic.get("category") == "artist_focus"`; `used_topics` drops a `done` topic whose `artist_done_at` is older than `ARTIST_RETURN_DAYS`)
- Test: `tests/test_autopilot.py`

**Interfaces:**
- Produces: `used_topics(state, now=None, skip_days=14, diversity_days=7, artist_return_days=ARTIST_RETURN_DAYS) -> set[str]`.
- Consumes: `iso(now)` already in `src/autopilot.py`; `_accept` needs `now`, so pass it from its caller.

- [ ] **Step 1: Write the failing tests**

```python
def test_artist_topic_returns_after_ninety_days():
    state = {"done": {"artist_focus_x": "pkg-1", "series_y_01": "pkg-2"},
             "artist_done_at": {"artist_focus_x": (NOW - timedelta(days=91)).isoformat()}}
    assert used_topics(state, NOW) == {"series_y_01"}

def test_artist_topic_inside_ninety_days_stays_used():
    state = {"done": {"artist_focus_x": "pkg-1"},
             "artist_done_at": {"artist_focus_x": (NOW - timedelta(days=30)).isoformat()}}
    assert used_topics(state, NOW) == {"artist_focus_x"}

def test_legacy_done_without_timestamp_stays_used():
    assert used_topics({"done": {"artist_focus_x": "pkg-1"}}, NOW) == {"artist_focus_x"}

def test_accept_records_artist_done_time(tmp_path):
    # run one artist_focus topic through _pilot (existing helper) and read state["artist_done_at"]
    ...
    assert state["artist_done_at"]["artist_focus_test"] == NOW.isoformat()
```

(The last test uses the file's `_pilot` helper with an `artist_focus` topic in the pool; assert the key and value, nothing else.)

- [ ] **Step 2: Run and see them fail.** `pytest tests/test_autopilot.py -k "ninety or legacy or artist_done" -v`

- [ ] **Step 3: Implement** as in Files. A curated spec key in `done` never gets an `artist_done_at` entry.

- [ ] **Step 4: Run** `pytest tests/test_autopilot.py tests/test_library_first_autopilot.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(autopilot): artist topics may return after 90 days`

### Task 3: Sourced research in the spec writer

**Files:**
- Modify: `src/spec_writer.py` (`check_spec` validates optional `sources`)
- Modify: `scripts/spec_writer.py` (`--pool` and `--overlay` options, defaults from `--data-root`, so a trial can use a scratch overlay)
- Modify: `ops/spec_writer/writer_prompt.md` (research step; no Bash self-check)
- Modify: `ops/spec_writer/review_prompt.md` (check every `sources` claim against its URL)
- Test: `tests/test_spec_writer.py`

**Interfaces:**
- Produces: spec field `sources: list[{"claim": str, "url": str}]` (optional; empty or absent means only brief facts were used). Failure codes `sources_malformed:<index>`.

- [ ] **Step 1: Write the failing tests**

```python
def test_sources_must_have_claim_and_http_url():
    spec = _spec(); spec["sources"] = [{"claim": "Born in Mora", "url": "https://www.wikidata.org/wiki/Q312616"},
                                      {"claim": "x", "url": ""}, {"claim": "", "url": "ftp://a"}]
    assert _check(spec) == ["sources_malformed:1", "sources_malformed:2"]

def test_spec_without_sources_still_passes():
    assert _check(_spec()) == []
```

- [ ] **Step 2: Run and see the first fail.** `pytest tests/test_spec_writer.py -v`

- [ ] **Step 3: Implement** the check (a source is well formed when `claim` is non-empty and `url` starts with `http://` or `https://`). Prompts:
  - Writer: when the brief and the museum record pages leave the post thin, run a small research step (WebSearch, then WebFetch) on these sources only: the museum that holds the work, Wikidata, Wikipedia for statements it cites, Getty vocabularies, Smarthistory, Britannica, a university or museum publication. List each outside claim in `sources`. Remove the "Before you finish" check section; the runner runs the check.
  - Review: a claim in the text that is not in the brief must appear in `sources`, and the reviewer opens that URL; an unlisted or unsupported claim means reject.

- [ ] **Step 4: Run** `pytest tests/test_spec_writer.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(spec-writer): sourced research step and review of sources`

### Task 4: Generate the artist pool and measure 14 topics

**Files:**
- Modify: `data/curatorial_topic_pool.json` (new `library_artist_*` topics, via the proposer)
- Modify: `/private/tmp/claude-501/s/537530708092/scratchpad/run_trial.py` (writer: `--tools Read,Write,Edit,Glob,WebSearch,WebFetch`, no Bash; unrestricted WebFetch and WebSearch; review: allow both `Write(...)` and `Edit(...)` on the verdicts folder)

- [ ] **Step 1: Propose.** `python scripts/propose_library_topics.py --library-db <prod DB> --apply`. Expected: `proposed` around 870 (record the exact number); spot-check 20 names for workshops, places or duplicates.
- [ ] **Step 2: Measure.** `python scripts/refresh_library_coverage.py --library-db <prod DB> --overlay <scratch>/overlay.json --apply` after copying the production overlay to `<scratch>/overlay.json`. Record how many new topics are rotation-eligible.
- [ ] **Step 3: Pick 14 artist topics.** Run `prepare --count 14 --pool <worktree pool> --overlay <scratch>/overlay.json` with the curated specs as exclusions, keeping only `library_artist_*` topics (rerun with a larger count if the rotation mixes in others).
- [ ] **Step 4: Write and review.** Two writer batches of 7, then `check --promote-to passed`, then the review.
- [ ] **Step 5: Report.** Drafts, code-floor passes, approved, the approval rate against the trial's 50%, the share of drafts that used `sources`, and usage (token calibration and weekly %).
- [ ] **Step 6: Commit** the pool change: `data(topics): artist topics from library clusters`.
