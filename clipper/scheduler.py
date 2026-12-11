"""Per-channel scheduling queue.

Each channel has its own folder. When scheduling runs, every video in the folder is uploaded to the channel's
YouTube account straight away, one after the other (oldest first). Each upload gets its own publish time,
spaced by the channel's interval (plus a random offset so posts don't look robotic), and YouTube itself
publishes them at those times. So this computer only has to be on while the uploads run, not until they go
live.

As soon as YouTube has accepted a video, it and its .txt are deleted from the folder (YouTube publishes it by
itself). A fingerprint of every uploaded file is kept so the same clip can never be scheduled twice."""
import hashlib
import json
import os
import random
import re
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, system, tags, youtube

STATE_FILE = config.DATA_DIR / "channels.json"
CHANNELS_DIR = system.videos_dir() / "Channels"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}

SETTLE_SECONDS = 120        # ignore files changed in the last 2 min (still being rendered or copied)
GLOBAL_GAP = 20             # short pause between back-to-back uploads, across all channels
LEAD = 15 * 60              # the first publish time is at least 15 min after its upload
DAILY_UPLOADS = int(os.getenv("YT_DAILY_UPLOADS", 100))  # API upload calls per day per Google Cloud project
LIVE_CHECK_EVERY = 10 * 60  # how often to ask YouTube whether scheduled videos have gone live
LIVE_GRACE = 2 * 60         # give YouTube a couple of minutes past the publish time
RETRY_AFTER = 15 * 60       # wait after a failed upload before trying again
LIMIT_MEMORY = 7 * 86400    # how long a limit learned from YouTube is kept before it's tested again
VERIFY_TIP = ("New or unverified channels get a lower limit; verifying the channel at youtube.com/verify "
              "raises it.")
MAX_FAILURES = 3            # after this many failures a file is skipped (left in the folder)
TICK = 20

DEFAULTS = {
    "enabled": False, "interval_minutes": 240, "jitter_minutes": 20,
    "window_start": "09:00", "window_end": "23:00", "daily_limit": 4,
    "privacy": "public", "category_id": "24", "made_for_kids": False, "notify": True,
    "runway_days": 7,  # the channel watcher keeps about this many days of videos lined up
}

_lock = threading.RLock()       # guards channels.json
_upload_lock = threading.Lock()  # one upload at a time
live: dict[str, dict] = {}       # channel id -> {"file", "pct"} while uploading


# ---------- State ----------

def _load() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"channels": [], "last_upload_at": 0}
    for c in state["channels"]:  # settings added in newer versions
        for k, v in DEFAULTS.items():
            c.setdefault(k, v)
    return state


def _save(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)  # atomic, so a crash never leaves a half-written file


def _find(state, cid):
    ch = next((c for c in state["channels"] if c["id"] == cid), None)
    if not ch:
        raise KeyError("Channel not found.")
    return ch


def update(cid: str, fn) -> dict:
    with _lock:
        state = _load()
        ch = _find(state, cid)
        fn(ch)
        _save(state)
        return ch


def channels() -> list[dict]:
    with _lock:
        return _load()["channels"]


def get(cid: str) -> dict:
    with _lock:
        return _find(_load(), cid)


# ---------- Channel management ----------

def _safe_name(name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", name).strip(" .")
    return re.sub(r"\s+", " ", s)[:60] or "Channel"


def add_channel(name: str, folder: str | None = None) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("Give the channel a name.")
    path = Path(folder).expanduser().resolve() if folder else CHANNELS_DIR / _safe_name(name)
    with _lock:
        state = _load()
        if any(Path(c["folder"]) == path for c in state["channels"]):
            raise ValueError(f"Another channel already uses {path}. Each channel needs its own folder.")
        path.mkdir(parents=True, exist_ok=True)
        ch = {"id": uuid.uuid4().hex[:10], "name": name, "folder": str(path), **DEFAULTS,
              "youtube": None, "needs_reconnect": False, "next_post_at": None, "paused_until": None,
              "status": "Not connected to YouTube", "last_error": None, "warning": None,
              "failures": {}, "hashes": [], "history": [],
              "force": False, "created_at": time.time()}
        state["channels"].append(ch)
        _save(state)
        return ch


def set_folder(cid: str, folder: str) -> dict:
    path = Path(folder).expanduser().resolve()
    with _lock:
        state = _load()
        if any(Path(c["folder"]) == path and c["id"] != cid for c in state["channels"]):
            raise ValueError("Another channel already uses that folder.")
        path.mkdir(parents=True, exist_ok=True)
        ch = _find(state, cid)
        ch["folder"] = str(path)
        _save(state)
        return ch


SETTING_TYPES = {"name": str, "enabled": bool, "interval_minutes": int, "jitter_minutes": int,
                 "window_start": str, "window_end": str, "daily_limit": int, "privacy": str,
                 "category_id": str, "made_for_kids": bool, "notify": bool, "runway_days": int}


def update_settings(cid: str, data: dict) -> dict:
    clean = {}
    for k, v in data.items():
        if k not in SETTING_TYPES:
            continue
        t = SETTING_TYPES[k]
        clean[k] = bool(v) if t is bool else t(v)
    if "interval_minutes" in clean and clean["interval_minutes"] < 15:
        raise ValueError("Keep at least 15 minutes between posts.")
    if "jitter_minutes" in clean:
        clean["jitter_minutes"] = max(0, clean["jitter_minutes"])
    if "daily_limit" in clean and not 1 <= clean["daily_limit"] <= 50:
        raise ValueError("Posts per day must be between 1 and 50.")
    if "runway_days" in clean and not 1 <= clean["runway_days"] <= 60:
        raise ValueError("Days to keep lined up must be between 1 and 60.")
    if "privacy" in clean and clean["privacy"] not in ("public", "unlisted", "private"):
        raise ValueError("Privacy must be public, unlisted or private.")
    for k in ("window_start", "window_end"):
        if k in clean and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clean[k]):
            raise ValueError("Times must look like 09:00.")
    if "name" in clean and not clean["name"].strip():
        raise ValueError("Name can't be empty.")

    def apply(ch):
        if clean.get("enabled") and not ch.get("youtube"):
            raise ValueError("Connect this channel to YouTube before turning posting on.")
        ch.update(clean)
        if clean.get("enabled"):
            ch["status"] = "Auto-scheduling on — new videos in the folder are uploaded and scheduled"
        elif clean.get("enabled") is False:
            ch["status"] = "Paused"

    with _lock:
        return update(cid, apply)


def remove_channel(cid: str) -> None:
    """Removes the channel from the scheduler and signs it out. Its folder and videos are left alone."""
    with _lock:
        state = _load()
        _find(state, cid)
        state["channels"] = [c for c in state["channels"] if c["id"] != cid]
        _save(state)
    youtube.disconnect(cid)


def connected(cid: str, info: dict) -> dict:
    def apply(ch):
        ch.update(youtube=info, needs_reconnect=False, last_error=None,
                  status="Connected — turn posting on when ready" if not ch["enabled"]
                  else "Auto-scheduling on")
    with _lock:
        for c in channels():
            if c["id"] != cid and (c.get("youtube") or {}).get("channel_id") == info["channel_id"]:
                youtube.disconnect(cid)
                update(cid, lambda ch: ch.update(youtube=None, enabled=False, status="Not connected to YouTube"))
                raise ValueError(f"“{info['title']}” is already connected to “{c['name']}”. "
                                 "Connect a different YouTube channel here.")
        return update(cid, apply)


def disconnect(cid: str) -> dict:
    youtube.disconnect(cid)
    return update(cid, lambda ch: ch.update(youtube=None, enabled=False, needs_reconnect=False,
                                            status="Not connected to YouTube"))


def post_now(cid: str, count: int | None = None) -> dict:
    """Upload and schedule the next `count` videos now (e.g. 1 to test). Without a count: as many as YouTube
    allows today. Never more than today's remaining allowance."""
    with _lock:
        state = _load()
        ch = _find(state, cid)
        if not ch.get("youtube") or ch.get("needs_reconnect"):
            raise ValueError("Connect this channel to YouTube first.")
        a = allowance(state, ch)
        if a["allowed"] <= 0:
            raise ValueError(a["reason"])
        n = min(count, a["allowed"]) if count and count > 0 else a["allowed"]
        ch["force"], ch["force_left"] = True, n
        ch["status"] = f"Scheduling {n} video(s) now…"
        _save(state)
        return ch


# ---------- Daily limits ----------

def _pacific_day_start() -> float:
    pt = ZoneInfo("America/Los_Angeles")
    return datetime.now(pt).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def uploads_today(state: dict) -> int:
    """Uploads made since the API quota last reset (midnight Pacific), across all channels."""
    start = _pacific_day_start()
    return sum(1 for c in state["channels"] for h in c["history"]
               if h.get("video_id") and h.get("posted_at", 0) >= start)


def _learned(entry: dict | None, now: float) -> int | None:
    """A limit YouTube showed us (the number of uploads that went through before it said stop)."""
    if entry and now - entry.get("at", 0) < LIMIT_MEMORY:
        return max(1, int(entry["count"]))
    return None


def daily_uploads(state: dict) -> int:
    """API uploads per day for the Google project: the setting, or what Google actually allowed, if lower."""
    learned = _learned(state.get("project_limit"), time.time())
    return min(DAILY_UPLOADS, learned) if learned else DAILY_UPLOADS


def channel_room(ch: dict, now: float | None = None) -> tuple[int | None, float | None]:
    """How many more uploads this channel can make in the current 24 hours before it hits the upload limit
    YouTube showed for it, and when the next one frees up. (None, None) while no limit is known."""
    now = now or time.time()
    limit = _learned(ch.get("channel_limit"), now)
    if not limit:
        return None, None
    recent = sorted(h["posted_at"] for h in ch["history"]
                    if h.get("video_id") and h.get("posted_at", 0) > now - 86400)
    if len(recent) < limit:
        return limit - len(recent), None
    return 0, recent[len(recent) - limit] + 86400 + 60


def allowance(state: dict, ch: dict) -> dict:
    """How many videos this channel can upload right now, and why not more."""
    now = time.time()
    waiting = len(queue(ch))
    left = max(0, daily_uploads(state) - uploads_today(state))
    room, frees = channel_room(ch, now)
    limit = _learned(ch.get("channel_limit"), now)
    if (state.get("quota_paused_until") or 0) > now:
        until = state["quota_paused_until"]
        return {"allowed": 0, "left_today": 0, "waiting": waiting, "resumes": until,
                "reason": f"The Google project's daily upload limit is used up. It resets "
                          f"{datetime.fromtimestamp(until):%a %H:%M}."}
    if (ch.get("paused_until") or 0) > now:
        until = ch["paused_until"]
        return {"allowed": 0, "left_today": left, "waiting": waiting, "resumes": until,
                "reason": f"YouTube's upload limit for this channel was reached. The rest continue by themselves "
                          f"{datetime.fromtimestamp(until):%a %H:%M} while the app is running. {VERIFY_TIP}"}
    if room == 0:
        return {"allowed": 0, "left_today": left, "waiting": waiting, "resumes": frees,
                "reason": f"YouTube lets this channel upload about {limit} videos a day, so the tool spreads the rest "
                          f"out. The next one uploads by itself {datetime.fromtimestamp(frees):%a %H:%M} while the "
                          f"app is running. {VERIFY_TIP}"}
    if not left:
        until = _next_quota_reset()
        return {"allowed": 0, "left_today": 0, "waiting": waiting, "resumes": until,
                "reason": f"All {daily_uploads(state)} uploads for today are used. They reset "
                          f"{datetime.fromtimestamp(until):%a %H:%M}."}
    if not waiting:
        return {"allowed": 0, "left_today": left, "waiting": 0, "resumes": None,
                "reason": "There are no videos in the folder to schedule."}
    allowed = min(waiting, left, room if room is not None else waiting)
    reason = ""
    if room is not None and allowed == room < min(waiting, left):
        reason = (f"YouTube lets this channel upload about {limit} videos a day, so the other "
                  f"{waiting - allowed} upload by themselves over the next days while the app is running.")
    return {"allowed": allowed, "left_today": left, "waiting": waiting, "resumes": None, "reason": reason}


# ---------- Queue ----------

def awaiting_live(ch: dict) -> list[dict]:
    """Uploaded and scheduled, but YouTube hasn't published them yet."""
    return [h for h in ch["history"] if h.get("state") == "scheduled"]


def queue(ch: dict, limit: int | None = None) -> list[Path]:
    """Videos waiting to be uploaded, oldest first. Files still being written, and files already uploaded
    (if their files are still there), are left out."""
    folder = Path(ch["folder"])
    if not folder.is_dir():
        return []
    kept = {h.get("path") for h in awaiting_live(ch)}
    now = time.time()
    files = []
    for p in folder.iterdir():
        if p.suffix.lower() not in VIDEO_EXT or p.name.startswith(".") or str(p) in kept:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if now - st.st_mtime < SETTLE_SECONDS or st.st_size == 0:
            continue
        files.append((st.st_mtime, p.name, p))
    files.sort()
    return [p for *_, p in files][:limit]


def waiting_count(ch: dict) -> int:
    """Videos in the folder not uploaded yet, including ones written in the last couple of minutes (the
    channel watcher counts a clip it has just made straight away)."""
    folder = Path(ch["folder"])
    if not folder.is_dir():
        return 0
    kept = {h.get("path") for h in awaiting_live(ch)}
    return sum(1 for p in folder.iterdir()
               if p.suffix.lower() in VIDEO_EXT and not p.name.startswith(".") and str(p) not in kept)


def _fingerprint(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _remove_posted(video: Path, details_file: str | None) -> None:
    video.unlink(missing_ok=True)
    if details_file:
        Path(details_file).unlink(missing_ok=True)


def _trim(history: list) -> None:
    """Keep the history short, but never drop a video whose files are still waiting to be deleted."""
    if len(history) > 300:
        keep = [h for i, h in enumerate(history) if i < 300 or h.get("state") == "scheduled"]
        history[:] = keep


# ---------- Publish times ----------

def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_window(ch: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    t, a, b = now.hour * 60 + now.minute, _minutes(ch["window_start"]), _minutes(ch["window_end"])
    if a == b:
        return True
    return a <= t < b if a < b else (t >= a or t < b)


def _window_open_after(ch: dict, dt: datetime) -> datetime:
    """Next time the publishing window opens, at or after dt."""
    h, m = divmod(_minutes(ch["window_start"]), 60)
    start = dt.replace(hour=h, minute=m, second=0, microsecond=0)
    return start if start >= dt else start + timedelta(days=1)


def _next_quota_reset() -> float:
    """YouTube API quota resets at midnight Pacific time."""
    pt = ZoneInfo("America/Los_Angeles")
    now = datetime.now(pt)
    reset = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return reset.timestamp()


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _goes_live(h: dict) -> float:
    return h.get("publish_at") or h["posted_at"]


def _count_on(ch: dict, day) -> int:
    return sum(1 for h in ch["history"] if not h.get("duplicate")
               and datetime.fromtimestamp(_goes_live(h)).date() == day)


def posted_today(ch: dict) -> int:
    """Videos going live today (already published or scheduled for later today)."""
    return _count_on(ch, datetime.now().date())


def scheduled(ch: dict, now: float | None = None) -> list[dict]:
    """Uploaded videos still waiting for their publish time, soonest first."""
    now = now or time.time()
    return sorted((h for h in ch["history"] if (h.get("publish_at") or 0) > now), key=lambda h: h["publish_at"])


def next_slot(ch: dict, now: float | None = None, taken: list[float] | None = None) -> float:
    """Publish time for the next upload: the interval (± offset) after the last scheduled video, moved into the
    publishing window and onto the next day when the daily limit is reached."""
    now = now or time.time()
    # Space from the latest video going live, whether it's already out or still scheduled.
    future = [_goes_live(h) for h in ch["history"] if not h.get("duplicate")] + list(taken or [])
    interval = ch["interval_minutes"] * 60
    jitter = min(ch.get("jitter_minutes", 0) * 60, interval / 2)
    last = max(future) if future else None
    t = last + interval + random.uniform(-jitter, jitter) if last else now + LEAD
    t = max(t, now + LEAD)
    counts: dict = {}
    for h in ch["history"]:
        if not h.get("duplicate"):
            d = datetime.fromtimestamp(_goes_live(h)).date()
            counts[d] = counts.get(d, 0) + 1
    if taken is not None:
        for x in taken:
            d = datetime.fromtimestamp(x).date()
            counts[d] = counts.get(d, 0) + 1
    for _ in range(1000):
        dt = datetime.fromtimestamp(t)
        if not in_window(ch, dt):
            t = _window_open_after(ch, dt).timestamp() + random.uniform(0, min(jitter, 15 * 60))
            continue
        if counts.get(dt.date(), 0) >= ch["daily_limit"]:
            nxt = datetime.combine(dt.date() + timedelta(days=1), datetime.min.time())
            t = _window_open_after(ch, nxt).timestamp() + random.uniform(0, min(jitter, 15 * 60))
            continue
        break
    return round(t / 60) * 60  # whole minutes


def plan(ch: dict, n: int) -> list[float]:
    """Publish times the next n videos in the queue would get (for the preview on the page)."""
    taken, out = [], []
    for _ in range(n):
        t = next_slot(ch, taken=taken)
        taken.append(t)
        out.append(t)
    return out


def _due(ch: dict, now: float) -> bool:
    if not ch.get("youtube") or ch.get("needs_reconnect"):
        return False
    if not (ch.get("force") or ch.get("enabled")):
        return False
    if ch.get("paused_until") and now < ch["paused_until"]:
        return False
    if ch.get("next_post_at") and now < ch["next_post_at"]:  # waiting to retry after a failure
        return False
    room, _ = channel_room(ch, now)
    return room != 0


# ---------- Uploading ----------

def tick() -> None:
    if not _upload_lock.acquire(blocking=False):
        return  # an upload is still running
    try:
        with _lock:
            state = _load()
        now = time.time()
        for c in state["channels"]:
            if _live_check_due(c, now):
                _check_live(c["id"])
        with _lock:
            state = _load()
        if now - state.get("last_upload_at", 0) < GLOBAL_GAP:
            return
        if (state.get("quota_paused_until") or 0) > now or uploads_today(state) >= daily_uploads(state):
            return  # the project's upload quota is used up for today
        due = [c for c in state["channels"] if _due(c, now)]
        # Take turns between channels: the one that uploaded longest ago goes first.
        due.sort(key=lambda c: (not c.get("force"), c.get("last_upload_at") or 0))
        for c in due:
            if _upload_next(c["id"]):
                return
    finally:
        _upload_lock.release()


def _upload_next(cid: str) -> bool:
    """Uploads the oldest video in the folder. Returns False when there was nothing to upload."""
    ch = get(cid)
    hashes = set(ch["hashes"])
    for video in queue(ch):
        if ch["failures"].get(video.name, 0) >= MAX_FAILURES:
            continue
        fp = _fingerprint(video)
        details = youtube.read_details(video)
        if fp in hashes:  # exact same file was already uploaded: never schedule it again
            pending = next((h for h in awaiting_live(ch) if h.get("fp") == fp), None)
            if pending:  # it was moved or renamed while waiting to go live: follow it, don't re-upload
                update(cid, lambda c: next(h for h in awaiting_live(c) if h.get("fp") == fp).update(
                    path=str(video), details_file=details["details_file"]))
                return True
            _remove_posted(video, details["details_file"])
            _log(cid, {"file": video.name, "title": details["title"], "duplicate": True})
            continue
        if not details["tags"]:
            update(cid, lambda c: c.update(status=f"Picking trending hashtags for “{details['title']}”…"))
            details = tags.ensure(video, details)
        _upload_one(ch, video, fp, details)
        return True

    stuck = [k for k, n in ch["failures"].items() if n >= MAX_FAILURES and (Path(ch["folder"]) / k).exists()]
    n = len(awaiting_live(ch))
    status = (f"{len(stuck)} video(s) failed {MAX_FAILURES}× and are skipped" if stuck else
              f"All caught up — {n} video(s) scheduled on YouTube. The computer can be off now; YouTube "
              f"publishes them by itself."
              if n else "Folder is empty — add videos to schedule them")
    if ch.get("force") or ch.get("status") != status:  # avoid rewriting the state file every tick
        update(cid, lambda c: c.update(force=False, force_left=None, status=status))
    return False


def _upload_one(ch: dict, video: Path, fp: str, details: dict) -> None:
    cid = ch["id"]
    publish_at = next_slot(ch) if ch["privacy"] == "public" else None
    size = video.stat().st_size
    left = len(queue(ch))
    live[cid] = {"file": video.name, "title": details["title"], "pct": 0, "publish_at": publish_at}
    update(cid, lambda c: c.update(status=f"Uploading “{details['title']}” ({left} left in the folder)…"))
    try:
        res = youtube.upload(cid, video, details, privacy=ch["privacy"], category_id=ch["category_id"],
                             made_for_kids=ch["made_for_kids"], notify=ch["notify"], publish_at=publish_at,
                             progress=lambda pct: live[cid].update(pct=pct))
    except youtube.QuotaError as e:
        reason, now = str(e), time.time()
        with _lock:
            state = _load()
            c = _find(state, cid)
            done_today = uploads_today(state)
            if reason == "rateLimitExceeded":  # too fast: short pause, not a daily limit
                c["next_post_at"] = now + RETRY_AFTER
                c["status"] = "YouTube asked to slow down — continuing in 15 minutes. Nothing was deleted."
            elif reason == "uploadLimitExceeded":  # this channel's own 24-hour limit
                in_24h = sum(1 for h in c["history"] if h.get("video_id") and h["posted_at"] > now - 86400)
                first = min((h["posted_at"] for h in c["history"]
                             if h.get("video_id") and h["posted_at"] > now - 86400), default=now)
                c["paused_until"] = max(first + 86400, now + 3600)
                c["limit_hit"] = {"kind": "channel", "at": now, "count": in_24h}
                # From now on stay just under it: about this many a day, spread out, instead of hitting it again.
                c["channel_limit"] = {"count": max(1, in_24h), "at": now}
                c["status"] = (f"YouTube allows this channel about {max(1, in_24h)} uploads a day. The rest continue "
                               f"by themselves {datetime.fromtimestamp(c['paused_until']):%a %H:%M} while the app is "
                               f"running, then about {max(1, in_24h)} a day. Nothing was deleted. {VERIFY_TIP}")
            else:  # quotaExceeded / dailyLimitExceeded: the whole Google project, all channels
                until = _next_quota_reset()
                state["quota_paused_until"] = until
                state["project_limit"] = {"count": max(1, done_today), "at": now}
                c["limit_hit"] = {"kind": "project", "at": now, "count": done_today}
                c["status"] = (f"The Google project's daily upload limit was reached after {done_today} uploads "
                               f"today. The rest continue {datetime.fromtimestamp(until):%a %H:%M} while the app is "
                               f"running. Nothing was deleted.")
            c["last_error"] = None
            _save(state)
        return
    except youtube.AuthError as e:
        update(cid, lambda c: c.update(needs_reconnect=True, last_error=str(e), force=False, force_left=None,
                                       status="Needs reconnecting to YouTube"))
        return
    except Exception as e:
        traceback.print_exc()

        def failed(c):
            n = c["failures"].get(video.name, 0) + 1
            c["failures"][video.name] = n
            c["last_error"] = f"{video.name}: {e}"
            c["next_post_at"] = time.time() + RETRY_AFTER
            c["status"] = (f"Upload failed ({n}/{MAX_FAILURES}), retrying in 15 min. The video was kept."
                           if n < MAX_FAILURES else
                           f"“{video.name}” failed {MAX_FAILURES}× — skipped (still in the folder).")
        update(cid, failed)
        return
    finally:
        live.pop(cid, None)

    # YouTube has the whole video. Record it (so it's never uploaded again).
    now = time.time()

    def done(c):
        c["hashes"].append(fp)
        c["history"].insert(0, {"file": video.name, "title": details["title"], "video_id": res["video_id"],
                                "url": f"https://youtube.com/shorts/{res['video_id']}",
                                "privacy": res.get("privacy"), "posted_at": now, "publish_at": publish_at,
                                "state": "scheduled" if publish_at else "live", "fp": fp, "size": size,
                                "path": str(video), "details_file": details["details_file"]})
        _trim(c["history"])
        c["failures"].pop(video.name, None)
        c["next_post_at"] = None
        c["last_upload_at"] = now
        c["last_error"] = None
        when = (f" — goes live {datetime.fromtimestamp(publish_at):%a %d %b %H:%M}"
                if publish_at else "")
        c["status"] = f"Uploaded “{details['title']}”{when}"
        if c.get("force_left"):
            c["force_left"] -= 1
            if c["force_left"] <= 0:  # asked for a set number: stop here
                c["force"], c["force_left"] = False, None
                c["status"] += ". Done — check it in YouTube Studio."
    with _lock:
        state = _load()
        done(_find(state, cid))
        state["last_upload_at"] = now
        _save(state)
    # YouTube has the file and will publish it by itself, so it's deleted straight away to free the space. The
    # fingerprint is kept, so the same clip can never be uploaded again.
    try:
        _remove_posted(video, details["details_file"])
    except OSError as e:  # fingerprint is saved, so it still won't be uploaded again
        update(cid, lambda c: c.update(last_error=f"Uploaded, but couldn't delete {video.name}: {e}"))


# ---------- Deleting files once videos are live ----------

def _live_check_due(ch: dict, now: float) -> bool:
    if not ch.get("youtube") or ch.get("needs_reconnect"):
        return False
    if now - (ch.get("last_live_check") or 0) < LIVE_CHECK_EVERY:
        return False
    return any((h.get("publish_at") or 0) <= now - LIVE_GRACE for h in awaiting_live(ch))


def _check_live(cid: str) -> None:
    """Ask YouTube about scheduled videos whose publish time has passed. Delete the video and its .txt only
    when YouTube shows it as published (public, or unlisted if you changed it in Studio)."""
    ch = get(cid)
    now = time.time()
    due = [h for h in awaiting_live(ch) if (h.get("publish_at") or 0) <= now - LIVE_GRACE]
    try:
        status = youtube.video_status(cid, [h["video_id"] for h in due])
    except youtube.AuthError as e:
        update(cid, lambda c: c.update(needs_reconnect=True, last_error=str(e), last_live_check=now))
        return
    except Exception as e:  # network trouble etc.: keep everything and try again later
        update(cid, lambda c: c.update(last_live_check=now, last_error=f"Couldn't check which videos are live: {e}"))
        return

    removed, problems = [], []
    for h in due:
        st = status.get(h["video_id"])
        if st is None:
            h["state"] = "missing"
            problems.append(f"“{h['title']}” was deleted on YouTube — its file was kept.")
        elif st["privacy"] in ("public", "unlisted"):
            path = Path(h["path"])
            try:
                if path.exists() and path.stat().st_size != h.get("size"):
                    problems.append(f"“{path.name}” changed since it was uploaded — kept, not deleted.")
                else:
                    _remove_posted(path, h.get("details_file"))
                    removed.append(h["title"])
                h["state"] = "live"
                h["privacy"] = st["privacy"]
                h["live_at"] = now
            except OSError as e:
                problems.append(f"“{path.name}” is live but couldn't be deleted: {e}")
        elif st.get("publish_at"):
            try:
                new = datetime.fromisoformat(st["publish_at"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                new = 0
            if new > now:  # rescheduled in YouTube Studio
                h["publish_at"] = new
            else:
                problems.append(f"“{h['title']}” should be live but YouTube still shows it as {st['privacy']} "
                                f"— files kept. Check it in YouTube Studio.")
        else:
            problems.append(f"“{h['title']}” is {st['privacy']} on YouTube with no publish time — files kept.")

    by_id = {h["video_id"]: h for h in due}

    def apply(c):
        for e in c["history"]:
            if e.get("video_id") in by_id:
                e.update(by_id[e["video_id"]])
        c["last_live_check"] = now
        c["warning"] = " ".join(problems[:3]) or None
        if removed:
            c["status"] = (f"{len(removed)} video(s) went live on YouTube: "
                           + ", ".join(f"“{t}”" for t in removed[:3]) + ("…" if len(removed) > 3 else ""))
    update(cid, apply)


def _log(cid, entry):
    def apply(c):
        c["history"].insert(0, {**entry, "posted_at": time.time()})
        _trim(c["history"])
    update(cid, apply)


# ---------- Background thread ----------

_started = False


_lock_file = None


def start() -> bool:
    """Start the background scheduler. Only one copy of the app may run it at a time (a second copy, e.g. a
    leftover test server, would upload the same videos twice), so this holds a lock file while running."""
    global _started, _lock_file
    if _started:
        return True
    from . import system
    if not system.single_instance_lock(config.DATA_DIR / ".scheduler.lock"):
        print("Another copy of this app is already running the YouTube scheduler — this copy will NOT upload. "
              "Close the other one first.")
        return False
    _started = True
    with _lock:  # an upload interrupted by a restart is retried; clear stale "uploading" status
        state = _load()
        for c in state["channels"]:
            if c.get("status", "").startswith("Uploading"):
                c["status"] = "Restarted — will retry the interrupted upload"
        _save(state)

    def loop():
        while True:
            try:
                tick()
            except Exception:
                traceback.print_exc()
            time.sleep(TICK)

    threading.Thread(target=loop, daemon=True, name="scheduler").start()
    return True
