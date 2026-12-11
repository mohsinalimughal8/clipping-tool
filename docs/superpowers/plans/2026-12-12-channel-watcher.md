# Channel Watcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Watch source YouTube channels, clip their new videos by themselves whenever a receiving channel has under a week of content lined up, and delete clips as soon as they are scheduled.

**Architecture:** New `clipper/watcher.py` holds the watch list (`watch.json` in the data folder), finds new videos with yt-dlp's flat listing, works out each receiving channel's runway and picks what to clip. `app.py` gives it a way to submit jobs to the existing clip queue and read their outcome, starts its loop, and exposes `/api/watch`. The Scheduler deletes files right after a scheduled upload.

**Tech Stack:** Python 3.12, Flask, yt-dlp (`extract_flat`), vanilla JS in `templates/scheduler.html`, pytest (dev only, not in requirements.txt).

**Spec:** `docs/superpowers/specs/2026-12-12-channel-watcher-design.md`

## Global Constraints

- Only videos posted after a source is added are clipped; the listing at add time is all marked seen.
- Find new videos at start-up and every 24 h (`CHECK_EVERY = 86400`); list the newest 15 Videos-tab entries (`LIST_COUNT = 15`), nothing downloaded.
- Drop a found video after 7 days unclipped (`PENDING_MAX_AGE = 7 * 86400`); drop after 3 failed clip attempts (`MAX_TRIES = 3`).
- Target runway per receiving channel: setting `runway_days`, default 7, allowed 1–60.
- Runway = max(0, last scheduled publish time − now) + waiting clips ÷ daily pace × 86400; daily pace = min(`daily_limit`, learned YouTube channel limit if any).
- Clip the newest found video first; at most one watcher job per receiving channel at a time.
- Watcher jobs use Auto clips (0), mode `crop`, captions `lower`, destination = the receiving channel's folder.
- Personal state lives in `config.DATA_DIR` (kept by updates). All UI copy in plain English, no jargon, same style as the Scheduler page.
- Version becomes 1.4.0.

## Review Focus

1. Pasted link variants (`@handle`, `@handle/videos`, `@handle/shorts`, `/channel/UC…`, a single video link) all resolve to that channel's Videos tab; anything else gives a plain error, nothing saved.
2. A failed or empty listing (network down, bot check) must not mark anything new or reset the seen list; the source shows the problem and the next check retries.
3. Tool restarted while a watcher job runs: the found video stays on the list and is picked again; nothing is lost or clipped twice once it succeeds.
4. Receiving channel deleted, or its folder missing: nothing is clipped for it and the source shows why.
5. The same video found by two sources for the same receiving channel is listed once.

---

### Task 1: Scheduler deletes clips once scheduled; runway setting

**Files:**
- Modify: `clipper/scheduler.py` (`DEFAULTS`, `update_settings`, end of `_upload_one`, `_check_live` status text; new `waiting_count`)
- Create: `tests/conftest.py`, `tests/test_scheduler_delete.py`

**Interfaces:**
- Produces: `scheduler.waiting_count(ch: dict) -> int` — video files in the channel folder not yet uploaded, **including** files newer than `SETTLE_SECONDS`. `DEFAULTS["runway_days"] = 7`, validated 1–60 in `update_settings`.

- [ ] **Step 1:** `tests/conftest.py` sets `os.environ["CLIPPER_DATA_DIR"]` to a fresh `tmp_path_factory` folder before any `clipper` import, and a fixture `state(tmp_path, monkeypatch)` pointing `scheduler.STATE_FILE` at `tmp_path/"channels.json"`.
- [ ] **Step 2:** Write failing tests:
  - `test_scheduled_upload_deletes_files`: channel with folder containing `a.mp4` + `a.txt` (mtime 10 min ago), `privacy="public"`, `youtube` set; monkeypatch `youtube.upload` to return `{"video_id": "X", "privacy": "private", "publish_at": "…"}`; call `scheduler._upload_next(cid)`; assert both files gone, history[0]["state"] == "scheduled", fingerprint in `hashes`.
  - `test_waiting_count_includes_fresh_files`: two .mp4 just written + one .txt → `waiting_count == 2`.
  - `test_runway_days_validated`: `update_settings(cid, {"runway_days": 0})` raises `ValueError`; 14 is saved.
- [ ] **Step 3:** Run `.venv/bin/python -m pytest tests -q` → the three fail.
- [ ] **Step 4:** Implement: in `_upload_one` remove the `if not publish_at:` condition so files are always removed after a successful upload; in `_check_live` change the "deleted from the folder" status to "{n} video(s) went live on YouTube: …"; add `runway_days` to `DEFAULTS`, its type to the `update_settings` table and the 1–60 check; add `waiting_count`.
- [ ] **Step 5:** Run tests → pass. Commit `scheduler: delete clips as soon as they're scheduled; runway setting`.

### Task 2: Watcher core (state, finding, picking)

**Files:**
- Create: `clipper/watcher.py`, `tests/test_watcher.py`

**Interfaces:**
- Consumes: `scheduler.get/channels/waiting_count/scheduled/_learned`, `source.ydl_base()`.
- Produces:
  - `WATCH_FILE = config.DATA_DIR / "watch.json"`; state `{"sources": [...], "pending": [...], "last_check": float}`. Source: `{"id","url","channel_id","name","target","enabled","seen": [ids], "last_check","last_error","last_clipped"}`. Pending: `{"video_id","url","title","source_id","target","found_at","rank","tries","last_error"}`.
  - `resolve(url: str) -> dict` `{"channel_id","name","videos_url"}` (network; `ValueError` with a plain message for non-channel links). `videos_url = f"https://www.youtube.com/channel/{channel_id}/videos"`.
  - `list_videos(videos_url: str) -> list[dict]` `{"id","title","url"}`, newest first, `LIST_COUNT` max, skipping entries without `duration` (live/upcoming). Raises on failure.
  - `add_source(url: str, target: str) -> dict`, `update_source(sid: str, data: dict) -> dict` (`enabled`, `target`), `remove_source(sid: str) -> None` (also drops its pending).
  - `check(now: float | None = None) -> None` — lists every enabled source; unseen ids → pending (dedupe on `(video_id, target)`), ids → seen (keep last 200); on error sets `last_error` and changes nothing else; drops pending older than `PENDING_MAX_AGE`; sets `last_check`.
  - `runway(ch: dict, now: float) -> float` seconds, per Global Constraints.
  - `pick(now: float, busy: set[str]) -> dict | None` — for each target not in `busy`, whose channel exists, folder exists, and `runway < runway_days*86400`: its pending entry with the highest `(found_at, -rank)`.
  - `finished(video_id: str, target: str, ok: bool, error: str | None) -> None` — ok: remove pending, set source `last_clipped` = title; fail: `tries += 1`, `last_error`, drop at `MAX_TRIES` and copy the error to the source's `last_error`.
  - `view() -> dict` for the API: sources with their pending counts, each target's runway in days.

- [ ] **Step 1:** Failing tests (monkeypatch `watcher.list_videos` / `watcher.resolve`; scheduler channels via the Task 1 fixture):
  - `test_add_marks_existing_seen` — add with listing [v3,v2,v1]; `check()` with the same listing → no pending.
  - `test_new_video_found` — then listing [v4,v3,…] → one pending v4 with target.
  - `test_failed_listing_changes_nothing` (Review 2) — `list_videos` raises → pending and seen unchanged, source `last_error` set.
  - `test_old_pending_dropped` — pending found 8 days ago removed by `check()`.
  - `test_dedupe_two_sources` (Review 5).
  - `test_runway` — `daily_limit=4`, 8 waiting files, last scheduled publish in 3 days → `runway ≈ 5 days`; with `channel_limit {"count":2,"at":now}` → 7 days.
  - `test_pick_newest_when_short` / `test_pick_none_when_covered` / `test_pick_skips_busy_target`.
  - `test_pick_skips_missing_channel_or_folder` (Review 4).
  - `test_finished_failure_drops_after_three`.
  - `test_resolve_variants` (Review 1) — monkeypatch the yt-dlp call; `@x`, `@x/videos`, `@x/shorts`, `/channel/UC…`, a watch URL all yield the same `videos_url`; `https://example.com` raises `ValueError`.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3:** Implement. `resolve`: for a watch/shorts/youtu.be URL use `source.youtube_info`'s `channel_id`; otherwise strip a trailing `/videos|/shorts|/streams|/featured`, `extract_info(url, extract_flat=True, playlistend=1)` and take `channel_id` (or `id` if it starts with `UC`) and `channel`/`uploader`. `list_videos`: `extract_flat="in_playlist"`, `playlistend=LIST_COUNT`. File access under one `threading.RLock`, writes via temp file + replace (as `scheduler._save` does).
- [ ] **Step 4:** Run → pass. Commit `watcher: find new videos on watched channels and pick what to clip`.

### Task 3: Run it in the app

**Files:**
- Modify: `clipper/watcher.py` (add `start`), `app.py` (job submit/status, `/api/watch`, start), `tests/test_watcher.py`

**Interfaces:**
- Produces: `watcher.start(submit: Callable[[str, str], str], status: Callable[[str], tuple[str, str | None]]) -> None` — `submit(url, dest)` returns a job id; `status(job_id)` returns `(status, error)` with status in `queued|running|done|error|missing`.
- Loop (daemon thread, every 60 s): on the first pass and when `now - last_check >= CHECK_EVERY`, `check()`; collect finished jobs → `finished(...)` (`missing` counts as not ok with "The tool was restarted", and is not counted as a try); then `pick(now, busy)` repeatedly, submitting each pick to `ch["folder"]` and adding its target to `busy`.
- API: `GET /api/watch` → `view()`; `POST /api/watch` `{url, target}`; `PATCH /api/watch/<sid>`; `DELETE /api/watch/<sid>`; `POST /api/watch/check` runs `check()` now in a thread. Errors through the existing `_guard`.
- Jobs created by the watcher carry `"source": "Watching: <video title>"` so Create clips shows them.

- [ ] **Step 1:** Failing test `test_loop_once_submits_and_finishes`: expose the loop body as `watcher._step(now, submit, status)`; fake submit records calls; first step submits newest pending to the channel folder; a second step with status `done` calls `finished` and, runway still short, submits the next one. Restart case (Review 3): status `missing` leaves the pending entry with `tries == 0`.
- [ ] **Step 2:** Run → fail. **Step 3:** Implement `_step`, `start`, the app wiring (`submit` builds the same job dict as `create_job` with `clips=0, mode="crop", captions="lower"` and puts it on `work`). Start the watcher only when `scheduler.start()` returned True (same single-copy rule). **Step 4:** Run → pass. Commit `app: run the channel watcher and add its API`.

### Task 4: Scheduler page UI, docs, version

**Files:**
- Modify: `templates/scheduler.html`, `README.md`, `START HERE.html`, `clipper/__init__.py`

- [ ] **Step 1:** "Watched channels" card under "Add a channel": link input + "Clips go to" select of your channels + **Watch** button; a row per source with name (link), its receiving channel, On/Off toggle, "Last checked …", "Last clipped …", videos waiting to be clipped, problem text, Remove. Line under the card: "Checks when the tool starts and once a day. Only videos posted after you add a channel are clipped." plus a **Check now** button. Each channel card shows "Lined up: N days" and the Publishing settings get "Keep this many days lined up" (`runway_days`).
- [ ] **Step 2:** README + START HERE: a short "Watching channels" section and the note that clips are deleted once scheduled. Version `1.4.0`.
- [ ] **Step 3:** Restart the app, verify in the browser pane: add a real channel (e.g. a small channel), see it listed with nothing waiting; Check now; the toggle and Remove work; no console errors; light/dark and phone width. Commit `ui: watched channels`.

### Task 5: End-to-end check

- [ ] With `CLIPPER_DATA_DIR` pointed at a scratch folder and a test scheduler channel (not connected, so nothing uploads): add a source, remove one id from its `seen` list to simulate a new video, set the channel's `runway_days` high, run one `_step` with the real app submit → a real clip job runs and clips land in the test folder; a second step makes no new job while the first runs. Delete the scratch data afterwards.
- [ ] Full test run `.venv/bin/python -m pytest tests -q` passes.
