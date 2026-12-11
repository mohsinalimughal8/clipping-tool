"""Channel watcher: keeps every channel stocked by clipping new videos from channels you follow.

You add source channels (other creators' YouTube channels) and pick which of your channels gets their clips.
When the tool starts, and once a day after that, each source's newest videos are listed (nothing is downloaded)
and any new ones go onto the receiving channel's "to clip" list. Videos already there when you added the source
are never clipped.

Every minute the tool works out how many days of videos each receiving channel has lined up: the time until
its last scheduled video goes live, plus the clips waiting in its folder at its daily pace. While that is under
the channel's target (a week by default), the newest video on its list is clipped into its folder, and the
Scheduler uploads the clips as usual. Videos that wait more than a week, or fail 3 times, are dropped."""
import json
import re
import threading
import time
import traceback
import uuid

from . import config, scheduler, source

WATCH_FILE = config.DATA_DIR / "watch.json"
DAY = 86400
CHECK_EVERY = DAY              # look for new videos once a day (and at every start)
LIST_COUNT = 15                # newest videos read from each source
PENDING_MAX_AGE = 7 * DAY      # a found video not clipped within a week is dropped
MAX_TRIES = 3                  # a video that fails to clip this many times is dropped
RETRY_AFTER = 3600             # wait this long before trying a failed video again
SEEN_KEEP = 200
STEP_EVERY = 60

_lock = threading.RLock()


# ---------- State ----------

def _load() -> dict:
    try:
        state = json.loads(WATCH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state.setdefault("sources", [])
    state.setdefault("pending", [])
    state.setdefault("last_check", 0)
    return state


def _save(state: dict) -> None:
    tmp = WATCH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(WATCH_FILE)


def _source(state: dict, sid: str) -> dict:
    s = next((s for s in state["sources"] if s["id"] == sid), None)
    if not s:
        raise KeyError("Watched channel not found.")
    return s


# ---------- YouTube (via yt-dlp, nothing downloaded) ----------

_VIDEO = re.compile(r"(youtu\.be/|/watch\?|/shorts/[\w-]{6,}|/live/)")


def _info(url: str, flat: bool) -> dict:
    import yt_dlp

    opts = {**source.ydl_base(), "skip_download": True}
    if flat:
        opts.update(extract_flat="in_playlist", playlistend=LIST_COUNT)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        if source.BOT_CHECK in str(e):
            raise source.BotCheckError(source.BOT_HELP) from e
        raise


def resolve(url: str) -> dict:
    """A channel link (or a link to one of its videos) -> {"channel_id", "name", "videos_url"}."""
    url = (url or "").strip()
    if url.startswith("@"):
        url = "https://www.youtube.com/" + url
    if url and "://" not in url:
        url = "https://" + url
    if not re.match(r"https?://([\w-]+\.)?(youtube\.com|youtu\.be)/", url):
        raise ValueError("Paste a link to a YouTube channel, like https://www.youtube.com/@name")
    if _VIDEO.search(url):
        info = _info(url, flat=False)
    else:
        url = re.sub(r"/(videos|shorts|streams|featured|playlists|community)/?$", "", url.split("?")[0])
        info = _info(url, flat=True)
    cid = info.get("channel_id") or (info.get("id") if str(info.get("id", "")).startswith("UC") else None)
    if not cid:
        raise ValueError("Couldn't find a YouTube channel at that link.")
    return {"channel_id": cid, "name": info.get("channel") or info.get("uploader") or cid,
            "videos_url": f"https://www.youtube.com/channel/{cid}/videos"}


def list_videos(videos_url: str) -> list[dict]:
    """The channel's newest regular videos, newest first. Live streams and premieres that haven't finished
    (no length yet) are left out; they're picked up by a later check."""
    info = _info(videos_url, flat=True)
    out = []
    for e in (info.get("entries") or [])[:LIST_COUNT]:
        if e and e.get("id") and e.get("duration"):
            out.append({"id": e["id"], "title": e.get("title") or e["id"],
                        "url": e.get("url") or f"https://www.youtube.com/watch?v={e['id']}"})
    return out


# ---------- Sources ----------

def add_source(url: str, target: str) -> dict:
    if not any(c["id"] == target for c in scheduler.channels()):
        _no_target()
    info = resolve(url)
    with _lock:
        state = _load()
        if any(s["channel_id"] == info["channel_id"] and s["target"] == target for s in state["sources"]):
            raise ValueError(f"{info['name']} is already watched for that channel.")
    current = list_videos(info["videos_url"])  # everything there now counts as already seen
    src = {"id": uuid.uuid4().hex[:10], "url": info["videos_url"], "channel_id": info["channel_id"],
           "name": info["name"], "target": target, "enabled": True, "seen": [v["id"] for v in current],
           "added_at": time.time(), "last_check": time.time(), "last_error": None, "last_clipped": None}
    with _lock:
        state = _load()
        state["sources"].append(src)
        _save(state)
    return src


def _no_target():
    raise ValueError("Choose which of your channels gets the clips.")


def update_source(sid: str, data: dict) -> dict:
    with _lock:
        state = _load()
        s = _source(state, sid)
        if "enabled" in data:
            s["enabled"] = bool(data["enabled"])
        if "target" in data:
            if not any(c["id"] == data["target"] for c in scheduler.channels()):
                _no_target()
            for p in state["pending"]:
                if p["source_id"] == sid:
                    p["target"] = data["target"]
            s["target"] = data["target"]
        _save(state)
        return s


def remove_source(sid: str) -> None:
    with _lock:
        state = _load()
        _source(state, sid)
        state["sources"] = [s for s in state["sources"] if s["id"] != sid]
        state["pending"] = [p for p in state["pending"] if p["source_id"] != sid]
        _save(state)


# ---------- Finding new videos ----------

def check(now: float | None = None) -> None:
    """List every enabled source and put videos not seen before on their channel's "to clip" list."""
    now = now or time.time()
    with _lock:
        sources = [dict(s) for s in _load()["sources"] if s["enabled"]]
    results = {}
    for s in sources:
        try:
            results[s["id"]] = (list_videos(s["url"]), None)
        except Exception as e:  # keep everything as it was; the next check tries again
            results[s["id"]] = (None, _short(e))
    with _lock:
        state = _load()
        for s in state["sources"]:
            if s["id"] not in results:
                continue
            videos, err = results[s["id"]]
            s["last_check"], s["last_error"] = now, err
            if videos is None:
                continue
            listed = {(p["video_id"], p["target"]) for p in state["pending"]}
            for rank, v in enumerate(videos):
                if v["id"] in s["seen"]:
                    continue
                if (v["id"], s["target"]) not in listed:
                    state["pending"].append({"video_id": v["id"], "url": v["url"], "title": v["title"],
                                             "source_id": s["id"], "target": s["target"], "found_at": now,
                                             "rank": rank, "tries": 0, "last_error": None})
                    listed.add((v["id"], s["target"]))
                s["seen"].append(v["id"])
            s["seen"] = s["seen"][-SEEN_KEEP:]
        state["pending"] = [p for p in state["pending"] if now - p["found_at"] < PENDING_MAX_AGE]
        state["last_check"] = now
        _save(state)


def _short(e: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
    return (msg or type(e).__name__)[:300]


# ---------- Deciding what to clip ----------

def runway(ch: dict, now: float) -> float:
    """Seconds of videos this channel has lined up: until its last scheduled video goes live, plus the clips
    waiting in its folder at its daily pace."""
    ahead = [h.get("publish_at") or 0 for h in scheduler.awaiting_live(ch)]
    scheduled = max(0.0, max(ahead, default=now) - now)
    pace = ch.get("daily_limit") or 1
    learned = scheduler._learned(ch.get("channel_limit"), now)
    if learned:
        pace = min(pace, learned)
    return scheduled + scheduler.waiting_count(ch) / max(1, pace) * DAY


def pick(now: float, busy: set[str]) -> dict | None:
    """The next video to clip: the newest one waiting for a channel that has less than its target lined up."""
    from pathlib import Path

    with _lock:
        state = _load()
    off = {s["id"] for s in state["sources"] if not s["enabled"]}
    pending = [p for p in state["pending"] if p["source_id"] not in off]
    chans = {c["id"]: c for c in scheduler.channels()}
    best = None
    for p in pending:
        ch = chans.get(p["target"])
        if not ch or p["target"] in busy or not Path(ch["folder"]).is_dir() or p.get("retry_at", 0) > now:
            continue
        if runway(ch, now) >= ch.get("runway_days", 7) * DAY:
            continue
        if best is None or (p["found_at"], -p["rank"]) > (best["found_at"], -best["rank"]):
            best = p
    return best


def finished(video_id: str, target: str, ok: bool, error: str | None, now: float | None = None) -> None:
    now = now or time.time()
    with _lock:
        state = _load()
        p = next((p for p in state["pending"] if p["video_id"] == video_id and p["target"] == target), None)
        if not p:
            return
        src = next((s for s in state["sources"] if s["id"] == p["source_id"]), None)
        if ok:
            state["pending"].remove(p)
            if src:
                src["last_clipped"], src["last_clipped_at"] = p["title"], now
        else:
            p["tries"] += 1
            p["last_error"] = error
            p["retry_at"] = now + RETRY_AFTER
            if p["tries"] >= MAX_TRIES:
                state["pending"].remove(p)
                if src:
                    src["last_error"] = f"Skipped “{p['title']}” after {MAX_TRIES} tries: {error}"
        _save(state)


# ---------- Running by itself ----------

_active: dict[str, tuple[str, str]] = {}  # receiving channel id -> (clip job id, video id) while clipping
_checked = False


def _step(now: float, submit, status, ready=lambda: True) -> None:
    """One pass: look for new videos when due, note finished clip jobs, start the next ones."""
    global _checked
    with _lock:
        last = _load()["last_check"]
    if not _checked or now - last >= CHECK_EVERY:
        _checked = True
        check(now)
    for target, (job, vid) in list(_active.items()):
        st, err = status(job)
        if st in ("queued", "running"):
            continue
        del _active[target]
        if st != "missing":  # a job lost to a restart isn't the video's fault: it's simply picked again
            finished(vid, target, st == "done", err, now)
    if not ready():  # no AI key yet: found videos wait (and still expire after a week)
        return
    while (p := pick(now, set(_active))) is not None:
        ch = scheduler.get(p["target"])
        _active[p["target"]] = (submit(p["url"], ch["folder"], p["title"]), p["video_id"])


def start(submit, status, ready=lambda: True) -> None:
    """Run the watcher in the background. submit(url, dest_folder, title) -> job id;
    status(job id) -> (status, error) with status one of queued, running, done, error, missing."""
    def loop():
        while True:
            try:
                _step(time.time(), submit, status, ready)
            except Exception:
                traceback.print_exc()
            time.sleep(STEP_EVERY)

    threading.Thread(target=loop, daemon=True, name="watcher").start()


def view() -> dict:
    """Everything the Scheduler page shows about watched channels."""
    now = time.time()
    with _lock:
        state = _load()
    chans = {c["id"]: c for c in scheduler.channels()}
    waiting = {}
    for p in state["pending"]:
        waiting[p["source_id"]] = waiting.get(p["source_id"], 0) + 1
    clipping = {vid for _, vid in _active.values()}
    sources = []
    for s in state["sources"]:
        ch = chans.get(s["target"])
        sources.append({k: v for k, v in s.items() if k != "seen"} | {
            "target_name": ch["name"] if ch else None, "waiting": waiting.get(s["id"], 0),
            "clipping": next((p["title"] for p in state["pending"]
                              if p["source_id"] == s["id"] and p["video_id"] in clipping), None)})
    lined_up = {cid: round(runway(c, now) / DAY, 1) for cid, c in chans.items()}
    return {"sources": sources, "last_check": state["last_check"], "next_check": state["last_check"] + CHECK_EVERY,
            "lined_up_days": lined_up}
