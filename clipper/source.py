"""Video sources: YouTube links (reviewed online, only clip sections downloaded) or local/uploaded files."""
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from . import config, system

_YDL_FIXED = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
              "color": "never"}  # plain error text (colour codes showed up as junk in the app)


def ydl_base() -> dict:
    """yt-dlp options, rebuilt on every use so a sign-in added on the Setup page works without a restart."""
    d = dict(_YDL_FIXED)
    if config.FFMPEG_NET:
        d["ffmpeg_location"] = config.FFMPEG_NET
    # Optional: your own YouTube sign-in (a cookies.txt file, or a browser such as firefox).
    # Helps when YouTube asks to "confirm you're not a bot".
    if config.YOUTUBE_COOKIES_FILE and Path(config.YOUTUBE_COOKIES_FILE).exists():
        d["cookiefile"] = config.YOUTUBE_COOKIES_FILE
    elif config.YOUTUBE_COOKIES_BROWSER:
        d["cookiesfrombrowser"] = (config.YOUTUBE_COOKIES_BROWSER,)
    return d

BOT_CHECK = "confirm you"  # "Sign in to confirm you're not a bot"


class BotCheckError(RuntimeError):
    pass


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, **system.NO_WINDOW,
    ).stdout
    data = json.loads(out)
    v = next(s for s in data["streams"] if s["codec_type"] == "video")
    return {
        "duration": float(data["format"]["duration"]),
        "width": int(v["width"]),
        "height": int(v["height"]),
        "has_audio": any(s["codec_type"] == "audio" for s in data["streams"]),
    }


# ---------- YouTube: review online ----------

def youtube_info(url: str) -> dict:
    """Video metadata only — nothing is downloaded."""
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({**ydl_base(), "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        if BOT_CHECK in str(e):
            raise BotCheckError(BOT_HELP) from e
        raise
    import time

    info["_fetched"] = time.time()
    info["_work"] = config.WORK_DIR / f"yt_{info['id']}"
    info["_work"].mkdir(parents=True, exist_ok=True)
    return info


def youtube_transcript(info: dict) -> list[dict] | None:
    """Fetch YouTube's own captions (word-timed when available) without downloading the video.
    Returns [{"w","s","e"}] or None if the video has no captions."""
    import yt_dlp

    cache = info["_work"] / "yt_transcript.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")) or None

    lang = (info.get("language") or "").split("-")[0]
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    track = None
    # Prefer the auto track in the original language (word-level timing), then manual subs, then English.
    for key in [f"{lang}-orig", lang] if lang else []:
        if key in auto:
            track = auto[key]
            break
    if not track and manual:
        track = manual.get(lang) or manual.get("en") or next(iter(manual.values()))
    if not track:
        orig = [k for k in auto if k.endswith("-orig")]
        track = auto.get(orig[0]) if orig else auto.get("en")
    if not track:
        cache.write_text("[]", encoding="utf-8")
        return None

    fmt = next((f for f in track if f.get("ext") == "json3"), None)
    if not fmt:
        cache.write_text("[]", encoding="utf-8")
        return None
    with yt_dlp.YoutubeDL(ydl_base()) as ydl:
        data = json.loads(ydl.urlopen(fmt["url"]).read().decode("utf-8"))

    words = []
    events = [e for e in data.get("events", []) if e.get("segs")]
    for i, ev in enumerate(events):
        t0 = ev.get("tStartMs", 0) / 1000
        dur = ev.get("dDurationMs", 0) / 1000
        segs = [s for s in ev["segs"] if s.get("utf8", "").strip()]
        if not segs:
            continue
        if any("tOffsetMs" in s for s in segs[1:]):  # word-timed auto captions
            for j, s in enumerate(segs):
                st = t0 + s.get("tOffsetMs", 0) / 1000
                nxt = t0 + segs[j + 1].get("tOffsetMs", 0) / 1000 if j + 1 < len(segs) else t0 + dur
                for w in s["utf8"].split():
                    words.append({"w": w, "s": round(st, 2), "e": round(max(nxt, st + 0.1), 2)})
        else:  # line-timed captions: spread words evenly over the line
            toks = " ".join(s["utf8"] for s in segs).split()
            step = (dur or 2.0) / max(len(toks), 1)
            for k, w in enumerate(toks):
                words.append({"w": w, "s": round(t0 + k * step, 2), "e": round(t0 + (k + 1) * step, 2)})
    # drop [Music], [Applause] and ">>" speaker-change markers
    words = [w for w in words if not re.fullmatch(r"\[.*\]|>+|-+", w["w"])]
    words.sort(key=lambda w: w["s"])
    for a, b in zip(words, words[1:]):  # a word ends no later than the next one starts
        a["e"] = round(max(a["s"] + 0.05, min(a["e"], b["s"])), 2)
    cache.write_text(json.dumps(words), encoding="utf-8")
    return words or None


def youtube_audio(info: dict, progress=None) -> Path:
    """Fallback when a video has no captions: download the audio track only."""
    import yt_dlp

    dest = info["_work"]
    existing = list(dest.glob("audio.*"))
    if existing:
        return existing[0]
    if progress:
        progress("No YouTube captions — downloading audio only to transcribe…")
    with yt_dlp.YoutubeDL({**ydl_base(), "format": "ba/b", "outtmpl": str(dest / "audio.%(ext)s")}) as ydl:
        ydl.download([info["webpage_url"]])
    return next(dest.glob("audio.*"))


BOT_HELP = ("YouTube asked to confirm this isn't a bot. Open Setup → \"YouTube download sign-in\" and add your "
            "YouTube sign-in (takes 2 minutes), then try again.")


def download_section(url: str, info: dict, start: float, end: float, progress=None) -> Path:
    """Download just [start, end] seconds of the video (up to 1080p).

    Reuses the video details fetched once by youtube_info(), so YouTube's page is not requested again for
    every clip (repeated requests are what trigger the "confirm you're not a bot" check). Only the media
    bytes for the section are fetched."""
    import copy
    import time

    import yt_dlp
    from yt_dlp.utils import download_range_func

    out = info["_work"] / f"section_{start:.1f}_{end:.1f}.mp4"
    if out.exists():
        return out
    opts = {
        **ydl_base(),
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out.with_suffix(".%(ext)s")),
        "download_ranges": download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": True,  # exact cut points
        # If YouTube's video server stalls or drops the connection, reconnect instead of failing
        # (a stalled read used to end in "ffmpeg exited with code 196" = network timeout).
        "external_downloader_args": {"ffmpeg_i": [
            "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
            "-reconnect_on_http_error", "5xx", "-reconnect_delay_max", "10", "-rw_timeout", "30000000",
        ]},
        "retries": 5,
    }

    attempts = 3
    for attempt in range(attempts):
        # Stream links expire after a few hours: refresh the details if they're old.
        if time.time() - info.get("_fetched", time.time()) > 4 * 3600:
            info.update(youtube_info(url))
        data = copy.deepcopy({k: v for k, v in info.items() if not k.startswith("_")})
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.process_ie_result(data, download=True)
            break
        except yt_dlp.utils.DownloadError as e:
            msg = str(e)
            log_error(info, f"section {start:.1f}-{end:.1f} attempt {attempt + 1}: {msg}")
            for part in info["_work"].glob(f"section_{start:.1f}_{end:.1f}*"):
                part.unlink(missing_ok=True)  # clear half-written files before retrying
            if attempt == attempts - 1:
                if BOT_CHECK in msg:
                    raise BotCheckError(BOT_HELP) from e
                raise
            wait = 15 * 2 ** attempt  # 15s, then 30s
            if progress:
                progress(f"YouTube connection hiccup; retrying this clip in {wait}s…")
            time.sleep(wait)
            if attempt >= 1 or "403" in msg:  # get fresh stream links before the last try
                info["_fetched"] = 0
    if not out.exists():
        out = next(info["_work"].glob(f"section_{start:.1f}_{end:.1f}.*"))
    return out


def log_error(info: dict, text: str) -> None:
    """Keep full error details in workspace/yt_<id>/errors.log for diagnosis."""
    from datetime import datetime

    try:
        with open(info["_work"] / "errors.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
    except OSError:
        pass


# ---------- Local files ----------

def from_file(path: Path) -> tuple[Path, str]:
    """Copy a local/uploaded file into the workspace. Returns (path, title)."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(8 * 1024 * 1024))
    h.update(str(path.stat().st_size).encode())
    dest = config.WORK_DIR / h.hexdigest()[:12]
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"source{path.suffix.lower() or '.mp4'}"
    if not target.exists():
        shutil.copy2(path, target)
    return target, path.stem
