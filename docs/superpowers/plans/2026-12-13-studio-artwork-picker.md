# Studio app: faster promote, artwork picker, Claude drafts, on-demand growth — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make library promote spend its time checking instead of waiting, let the Studio API build a draft from hand-picked works, and give the Artfolio Studio app an artwork picker, a one-click draft with Claude-written copy, and an on-demand "Şimdi büyüt" button.

**Architecture:** Two server PRs from `main`: (A) `perf/faster-promote` changes `src/library_promotion.py` (per-host stats, short probe timeout, per-run host breaker, concurrent hosts with one SQLite writer); (B) `feat/studio-artwork-picker` exposes `pinned_ids` on `POST /api/generate`. The app (artifact `86c91373-e426-4465-827a-f06eca667271`) is edited with `edit_version`: read-only SQL for the picker, the existing curl `api()` helper for Studio, `claude.use("sample")` for copy, and a spawned CLI for promote.

**Tech Stack:** Python 3.10, sqlite3, requests, pytest, `concurrent.futures`; artifact page JS (runtime contract 0.2.110, `desktop` + `sample` capabilities).

**Spec:** `docs/superpowers/specs/2026-12-13-studio-artwork-picker-design.md`

## Global Constraints

- Works only from `archive_tier = 'publish_ready'`; works in approved packages are hidden from the picker.
- Viewer copy: natural English, zero em-dashes (`—`); the app auto-replaces `—` with `, ` and says so; the gate re-runs on save.
- These flows never approve, queue or publish. Drafts use `use_gemini: false`; no Gemini, no server-side Claude.
- Promote rules unchanged: same selection query, judge, allowlists and refused-host handling; only timing and order of checking change.
- Main checkout stays on `main`; work in `.worktrees/`; no `git push` or PR without the owner's OK; restart `com.artfolio.studio` after a merge.
- App UI text in Turkish; code, commits and identifiers in English.

## Review Focus

- A host that times out on every request: the run must move on to other hosts within seconds, not minutes (Task 2 test `test_host_breaker_pauses_failing_host`).
- `should_stop` / runtime limit while probes are in flight: the run stops, applies finished results, drops the rest, and the dropped rows stay unlogged so a later run checks them (Task 3 test `test_stop_mid_run_leaves_unprobed_rows_for_later`).
- Two rows with the same `dedup_key` probed concurrently: still only one is promoted (Task 3 test `test_concurrent_duplicates_promote_once`).
- `pinned_ids` naming a work that is not publish_ready or appears twice: 400 with the id named, no draft written (Task 5 tests).
- Claude unavailable (`sample` null, `not_granted`, `rate_limited`): draft stays with template copy, error shown, no retry loop (Task 7 manual check).

---

## Part A — branch `perf/faster-promote` (worktree `.worktrees/faster-promote`, from `main`)

### Task 1: Per-host promote stats and a baseline measurement

**Files:**
- Modify: `src/library_promotion.py` (`promote`)
- Test: `tests/test_library_promotion.py`

**Interfaces:**
- Produces: `promote(...)["stats"]` gains keys `host:<host>:requests`, `host:<host>:transient`, `host:<host>:ms` (int, summed probe wall time) and `transient:<reason>` (e.g. `transient:net_ConnectTimeout`).

- [ ] **Step 1: Write the failing test**

```python
def test_stats_count_requests_and_failures_per_host(conn):
    _seed(conn, n=3, host="images.example-museum.org")   # use the file's existing seeding helper
    flaky = iter([{"ok": False, "reason": "net_ConnectTimeout", "status": None, "transient": True}])
    out = lp.promote(conn, phases=("museums",), limit=10, sleep=lambda s: None,
                     probe=lambda u: next(flaky, None) or _ok()(u))
    s = out["stats"]
    assert s["host:images.example-museum.org:requests"] == 3
    assert s["host:images.example-museum.org:transient"] == 1
    assert s["transient:net_ConnectTimeout"] == 1
    assert "host:images.example-museum.org:ms" in s
```

- [ ] **Step 2: Run it:** `.venv/bin/pytest tests/test_library_promotion.py::test_stats_count_requests_and_failures_per_host -v` → FAIL (KeyError).
- [ ] **Step 3: Implement** the counters inside the probe loop of `promote` (time the probe with `time.perf_counter`).
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_library_promotion.py -v` → all PASS.
- [ ] **Step 5: Baseline on a copy (network, no writes to production).**
  Run: `.venv/bin/python scripts/collect_artwork_library.py copy --to /private/tmp/claude-501/s/086166160812/scratchpad/promote_base.sqlite3`
  then `.venv/bin/python scripts/collect_artwork_library.py --db /private/tmp/claude-501/s/086166160812/scratchpad/promote_base.sqlite3 promote --limit 5000 --max-runtime 900 > /private/tmp/claude-501/s/086166160812/scratchpad/promote_base.json`
  (check the actual `--db` position with `--help` first). Record checked-per-minute and the top hosts by `transient` and `ms` in the PR description. Do not run during 01:30–08:00 local.
- [ ] **Step 6: Commit** `git commit -m "feat(promote): per-host request, failure and latency stats"`

### Task 2: Short probe timeout and a per-run host breaker

**Files:**
- Modify: `src/library_collection.py` (`probe_image`), `src/library_promotion.py` (`promote`, `_probe_with_hosts`)
- Test: `tests/test_library_promotion.py`

**Interfaces:**
- Produces: `probe_image(url, *, ..., timeout: float | tuple[float, float] = 20.0)` (default unchanged for other callers); `promote(..., probe_timeout: tuple[float, float] = (5.0, 10.0), max_host_failures: int = 5)`; stats key `host_paused:<host>`.
- Rule: after `max_host_failures` consecutive transient failures on one host, that host is skipped for the rest of the run (`skipped_paused_host` counter), exactly like a refused host; one success resets the count. Paused rows are not logged, so later runs retry them.

- [ ] **Step 1: Write the failing tests**

```python
def test_host_breaker_pauses_failing_host(conn):
    _seed(conn, n=8, host="slow.example.org"); _seed(conn, n=2, host="fast.example.org")
    calls = []
    def probe(u):
        calls.append(u)
        if "slow." in u:
            return {"ok": False, "reason": "net_ReadTimeout", "status": None, "transient": True}
        return _ok()(u)
    out = lp.promote(conn, phases=("museums",), limit=20, sleep=lambda s: None, probe=probe, max_host_failures=5)
    assert sum("slow." in u for u in calls) == 5
    assert out["stats"]["host_paused:slow.example.org"] == 1
    assert out["promoted"] == 2

def test_success_resets_host_failure_count(conn): ...
    # alternate fail, ok, fail, ok ... on one host: never paused, every row probed
```

- [ ] **Step 2: Run** → FAIL (unexpected keyword `max_host_failures`).
- [ ] **Step 3: Implement** the breaker in `promote`; pass `timeout=probe_timeout` through `_probe_with_hosts` to `lc.probe_image`.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_library_promotion.py -v` → PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(promote): short probe timeout and per-run host breaker"`

### Task 3: Check different hosts concurrently, one SQLite writer

**Files:**
- Modify: `src/library_promotion.py` (`promote`)
- Test: `tests/test_library_promotion.py`

**Interfaces:**
- Produces: `promote(..., concurrency: int = 4)`; `concurrency=1` keeps today's serial order (existing tests run with it unchanged or with the default and still pass).
- Algorithm (not determined by the signature): selection stays in the main thread. Rows are queued per host. Each host gets at most one probe in flight and keeps its own politeness gap (`lc.VERIFY_HOST_INTERVAL` / `lc.DEFAULT_HOST_INTERVAL`); at most `concurrency` hosts are probed at once (`ThreadPoolExecutor`). Results come back to the main thread, which alone calls `judge`, `_apply`, `_log`, `lc.record_failure`, updates `dedup`, the breaker and the stats. `should_stop` and `max_runtime_s` are checked in the main loop; on stop, cancel queued probes, apply results already returned, and leave unprobed rows untouched.

- [ ] **Step 1: Write the failing tests**

```python
def test_concurrency_overlaps_hosts(conn):
    for h in ("a.example.org", "b.example.org", "c.example.org"):
        _seed(conn, n=4, host=h)
    def probe(u):
        time.sleep(0.05); return _ok()(u)
    t = time.perf_counter()
    out = lp.promote(conn, phases=("museums",), limit=50, probe=probe, concurrency=3)
    assert out["checked"] == 12
    assert time.perf_counter() - t < 12 * 0.05 * 0.6

def test_concurrent_and_serial_give_same_verdicts(conn_factory):
    # same seeded DB twice; concurrency=1 vs 4 with a deterministic fake probe;
    # compare {canonical_id: verdict} from library_promotion_log: equal

def test_concurrent_duplicates_promote_once(conn):
    # two rows, same dedup_key, different hosts, concurrency=2: exactly one promoted

def test_stop_mid_run_leaves_unprobed_rows_for_later(conn):
    # should_stop flips after 3 results; rows never probed have no library_promotion_log entry
```

  The real `sleep` is used in `test_concurrency_overlaps_hosts`; keep host gaps at 0 there via `monkeypatch.setattr(lc, "DEFAULT_HOST_INTERVAL", 0.0)`.
- [ ] **Step 2: Run** → FAIL (unexpected keyword `concurrency`).
- [ ] **Step 3: Implement** as described above.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_library_promotion.py tests -k "promot or library" -v` → PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(promote): probe different hosts concurrently with a single writer"`

### Task 4: CLI flag, before/after measurement, PR A

**Files:**
- Modify: `scripts/collect_artwork_library.py` (`promote` subparser and `cmd_promote`), `scripts/library_nightly.py` only if it passes promote kwargs explicitly
- Test: `tests/test_library_promotion.py` (CLI parse test if the file has one; else none)

- [ ] **Step 1:** Add `--concurrency` (int, default 4) to the `promote` subparser and pass it through; the nightly job gets the default.
- [ ] **Step 2: After run on a fresh copy** with the same command as Task 1 Step 5 (new copy path `promote_after.sqlite3`, same 900 s). Expected: checked-per-minute clearly above the baseline.
- [ ] **Step 3: Verdict check:** for canonical ids present in both copies' `library_promotion_log`, `verdict` is equal (SQL `ATTACH` diff, report mismatches; expected 0 apart from `duplicate_of` ordering, which must be explained if any).
- [ ] **Step 4: Full suite:** `.venv/bin/pytest -q` → PASS.
- [ ] **Step 5: Commit**, then ask the owner before `git push` and opening PR A (body: baseline vs after numbers, verdict check).

## Part B — branch `feat/studio-artwork-picker` (worktree `.worktrees/studio-artwork-picker`)

### Task 5: `pinned_ids` on `POST /api/generate`

**Files:**
- Modify: `src/studio/server.py` (`/api/generate` handler), `src/studio/service.py` (`generate_drafts`)
- Test: `tests/test_carousel_studio_server.py`, `tests/test_studio_pinned_selection.py`

**Interfaces:**
- Consumes: existing `StudioService.generate_drafts(..., pinned_ids: list[str] | None)`; `pinned_ids[0]` is the cover (existing `test_pinned_ids_fix_cover_and_inner_order`).
- Produces: request body `{"topic_id": str, "pinned_ids": [str, ...], "count": 1, "use_gemini": false}` → `201 {"generated": [pkg], "count": 1}`. Errors are `400 {"error": ...}` naming the offending id.
- Rules: `pinned_ids` is a list of 4 to 7 unique non-empty strings (constants `PINNED_MIN = 4`, `PINNED_MAX = 7` in `service.py`); every id is `archive_tier = 'publish_ready'` in the library DB (checked in `generate_drafts` before selection, one query).

- [ ] **Step 1: Write the failing tests**

```python
# test_carousel_studio_server.py, using the file's server fixture and a fake service
def test_generate_passes_pinned_ids(...):   # body with 5 ids → fake service got pinned_ids == the 5 ids
def test_generate_rejects_pinned_ids_not_a_list(...):   # "pinned_ids": "a,b" → 400
# test_studio_pinned_selection.py
def test_pinned_ids_count_outside_4_to_7_is_refused(tmp_path, monkeypatch):   # 3 and 8 → StudioError 400
def test_duplicate_pinned_id_is_refused(tmp_path, monkeypatch):   # 400, message contains the id
def test_pinned_work_not_publish_ready_is_refused(tmp_path, monkeypatch):   # research_only id → 400 naming it, no package dir written
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_carousel_studio_server.py tests/test_studio_pinned_selection.py -v` → new tests FAIL.
- [ ] **Step 3: Implement** parsing in `server.py` and the checks in `generate_drafts`.
- [ ] **Step 4: Run** the two files, then `.venv/bin/pytest -q` → PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(studio): build a draft from pinned publish_ready works via the API"`; ask the owner before push / PR B. After merge: `launchctl kickstart -k gui/$(id -u)/com.artfolio.studio`.

## Part C — the app (artifact edits after PR B is merged and the service restarted)

Read the live artifact with `read_artifact` before each edit; publish with `edit_version` on that version. Each task ends with the owner clicking through it (Claude's screen access to the app is read-only) and a screenshot check.

### Task 6: "Eser seç" view

**Interfaces:**
- Consumes: `REPO`, `el`, `shq`, `api()`, `sql()`, `readJson()`, `nf`, `showWide()`/`renderWide()`, `loadAll()`/`pkgs` already in the page.
- Produces: nav section `<div class="sec">Üret</div>` with `button[data-w="pick"]`; state `PICK = { topicId, ids: string[] /* ids[0] = cover */ }`; function `usedIds(): Set<string>` (canonical ids of works in packages with status `approved`, from `pkgs`; `loadAll` must keep each package's artwork canonical ids).

- [ ] **Step 1:** Topic list: the 94 measured topics from `library_coverage.json` joined to `curatorial_topic_pool.json` (title_en, title_tr), verified_ready first, then by coverage; a filter box over titles.
- [ ] **Step 2:** Candidates for a topic: read-only SQL joining `artworks_fts` (MATCH built from the topic's `selection_criteria.search_queries` and `artist`, each phrase quoted, FTS special characters stripped) to `normalized_artworks` with `archive_tier='publish_ready'`, `LIMIT 120`; minus `usedIds()`. A free search box runs the same query on its text. Show title, artist, date, museum.
- [ ] **Step 3:** Thumbnails: IIIF URLs (`/full/` in the path) rewritten to `/full/!400,400/0/default.jpg`; others as is. Check in the app that remote images load; if they are blocked, fetch with `curl` into `~/Library/Caches/ArtfolioStudio/thumbs/<cid>.jpg` and read through `D.fs`.
- [ ] **Step 4:** Selection tray: click to add/remove, arrows to reorder, star sets index 0 (cover); counter `n / 4-7`; "Taslak oluştur" enabled only for 4 to 7 works and when `studioUp()`.
- [ ] **Step 5:** Verify the candidate SQL in a shell for two topics (one verified_ready, one needs_research) and that no returned id is in an approved package; publish; owner opens the view; screenshot check.

### Task 7: One-click draft with Claude copy

**Interfaces:**
- Consumes: Task 6 `PICK`; Task 5 API; existing `POST /api/packages/{id}/regenerate {mode:"edit_copy", revision, headline, caption}`.
- Produces: `async function writeCopyWithClaude(pkgId: string): Promise<void>` (also used by a "Claude'a yeniden yazdır" button on draft side panels).

- [ ] **Step 1:** Declare capabilities first: `declare_capabilities` with the page's whole declaration (`desktop` as today plus `sample: {}`); check with `read_declaration`.
- [ ] **Step 2:** "Taslak oluştur": `api("POST", "/api/generate", {topic_id, pinned_ids: PICK.ids, count: 1, use_gemini: false})`, then `loadAll()`, switch to "Taslaklar", select the new id, status line "Claude metni yazıyor…".
- [ ] **Step 3:** `writeCopyWithClaude`: read the manifest; facts via `sql("select canonical_id, field, value, source from artwork_facts where canonical_id in (...) and verification_status = 'verified'")` (check the exact verified status values in the DB first); prompt = topic title/description + per work title, artist, date, museum, medium, description + facts + rules (English, no em-dash, no fact beyond the data, headline at most 120 characters, caption in the style of the approved captions, two of which are included as examples) → `sample.json(prompt, {modelTier: "default"})` expecting `{headline, caption}`.
- [ ] **Step 4:** Replace `—` (with surrounding spaces) by `, `, collapse `,,` and `, .`; if anything was replaced, say so in the status line. Save with `edit_copy`; show the returned gate result or blocker messages.
- [ ] **Step 5:** Errors: `sample` null → hide the Claude step and say why; `not_granted` → explain and stop; `rate_limited` → message, no retry; JSON missing fields → one retry, then error. The draft keeps its template copy in every failure.
- [ ] **Step 6:** Owner runs it on a verified_ready topic with 5 works; check: draft listed, Claude copy saved, gate result shown, `grep -c "—"` on the new manifest's caption is 0.

### Task 8: "Şimdi büyüt" on the Büyüme tab

**Interfaces:**
- Consumes: PR A merged (promote has `--concurrency`), `loadLibrary()`.
- Produces: buttons "Şimdi büyüt" with a 20 / 45 / 90 minute choice and "Durdur".

- [ ] **Step 1:** Disabled when the library lock file exists (path from `lc.LOCK_FILENAME` in the CLI's control dir; read it once with `grep` and hard-code the path in the page) or the local time is between 01:30 and 08:00.
- [ ] **Step 2:** Confirm, then spawn `.venv/bin/python scripts/collect_artwork_library.py promote --limit 100000 --max-runtime <min(choice, seconds until 01:30)> --backup` in `REPO`; stream output into a small log box; "Durdur" runs `collect_artwork_library.py stop`.
- [ ] **Step 3:** On exit show checked, promoted and reject reasons from the JSON output, then `loadLibrary()`; non-zero exit shows the stderr tail.
- [ ] **Step 4:** Owner runs 20 minutes outside the nightly window; check counts rose in Büyüme; then `.venv/bin/python scripts/collect_artwork_library.py integrity` (with its required `--baseline` per `--help`) passes.
