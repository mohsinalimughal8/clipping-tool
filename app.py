#!/usr/bin/env python3
"""Local web app: paste a YouTube link or upload a video, get captioned Shorts back. Works on Windows and Mac.
Start it with "Start Clipping Tool" (Mac: .command, Windows: .bat), or: python app.py --open"""
import json
import os
import queue
import re
import socket
import sys
import threading
import traceback
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import quote

APP_ID = "clipping-tool"
DEFAULT_PORT = 5050


def _ours(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
            return json.load(r).get("app") == APP_ID
    except Exception:
        return False


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _choose_port() -> int:
    """Use 5050 (or $PORT). If this app is already running there, just open it in the browser and quit.
    If something else uses the port, take the next free one. Decided before the YouTube module is loaded,
    because Google sends you back to this exact address after signing in."""
    want = int(os.getenv("PORT") or DEFAULT_PORT)
    for port in range(want, want + 20):
        if _free(port):
            return port
        if _ours(port):
            print(f"The Clipping Tool is already running: http://127.0.0.1:{port}")
            if "--open" in sys.argv:
                webbrowser.open(f"http://127.0.0.1:{port}")
            sys.exit(0)
    sys.exit(f"Ports {want}–{want + 19} are all in use. Close some programs and try again.")


if __name__ == "__main__":
    os.environ["PORT"] = str(_choose_port())

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file  # noqa: E402
from werkzeug.utils import secure_filename  # noqa: E402

from clipper import config, pipeline, scheduler, system, watcher, youtube  # noqa: E402
from clipper import __version__  # noqa: E402

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 ** 3  # 8 GB uploads

UPLOADS = config.WORK_DIR / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)

jobs: dict[str, dict] = {}
work: "queue.Queue[str]" = queue.Queue()


def worker():
    while True:
        job_id = work.get()
        job = jobs[job_id]
        job["status"] = "running"

        def progress(msg):
            if job["log"] and job["log"][-1].split("…")[0] == msg.split("…")[0]:
                job["log"][-1] = msg  # update progress lines in place
            else:
                job["log"].append(msg)

        try:
            res = pipeline.run(url=job["url"], file=job["file"], max_clips=job["clips"], mode=job["mode"],
                               caption_position=job["captions"], progress=progress, dest=job["dest"])
            job.update(status="done", result=res)
        except Exception as e:  # report any failure to the UI
            traceback.print_exc()
            job.update(status="error", error=friendly_error(e))


threading.Thread(target=worker, daemon=True).start()

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[(?:\d+;)*\d*m")
# Known problems, explained in plain words (matched against the raw error text, lower-cased).
_EXPLAIN = [
    (("requested format is not available", "n challenge", "formats may be missing", "only images are available"),
     "YouTube changed something on its side and the video downloader needs an update. Close this tool and open it "
     "again: it updates the downloader every time it starts. If it still fails, try again in a day; fixes usually "
     "arrive within a day or two."),
    (("private video",), "This video is private, so it can't be clipped. Use a public or unlisted video."),
    (("sign in to confirm your age", "age-restricted", "inappropriate for some users"),
     "This video is age-restricted. Add your YouTube sign-in in Setup (\"YouTube download sign-in\"), then try again."),
    (("video unavailable", "this video is not available", "removed by the uploader", "not made this video available"),
     "YouTube says this video isn't available (removed, blocked in your country, or members only)."),
    (("http error 429", "too many requests"),
     "YouTube is asking the tool to slow down. Wait 30 minutes and try again, or add your YouTube sign-in in Setup."),
    (("getaddrinfo", "failed to resolve", "name or service not known", "network is unreachable",
      "connection refused", "connectionerror", "timed out"),
     "The tool couldn't reach the internet. Check your connection and try again."),
    (("api key not valid", "api_key_invalid", "invalid_api_key", "incorrect api key", "permission_denied"),
     "Your AI key was refused. Open Setup and paste a new key under \"AI key\"."),
    (("resource_exhausted", "quota", "rate limit"),
     "Your AI key has reached its limit for now. Wait a while (free Gemini keys reset daily), or add a paid key in Setup."),
]


def friendly_error(e: Exception) -> str:
    """Turn a raw error into one clear sentence for the person using the tool (full details stay in the console)."""
    raw = _ANSI.sub("", str(e) or e.__class__.__name__).strip()
    low = raw.lower()
    for needles, text in _EXPLAIN:
        if any(n in low for n in needles):
            return text
    raw = re.sub(r"^(ERROR:\s*)?(\[[\w:]+\]\s*[\w-]+:\s*)?", "", raw)  # drop "ERROR: [youtube] abc123:" prefixes
    return raw[:400]


def _setup_state() -> dict:
    try:
        provider = config.llm_provider()
    except ValueError:
        provider = None
    key = {"gemini": config.GEMINI_API_KEY, "openai": config.OPENAI_API_KEY,
           "claude": os.getenv("ANTHROPIC_API_KEY")}.get(provider or "", "") or ""
    return {
        "ai": {"provider": provider, "ready": bool(provider), "hint": f"…{key[-4:]}" if len(key) > 8 else ""},
        "google": youtube.client_secret_ok(),
        "cookies": bool(config.YOUTUBE_COOKIES_FILE and Path(config.YOUTUBE_COOKIES_FILE).exists()),
        "channels": len(scheduler.channels()),
        "connected": sum(1 for c in scheduler.channels() if c.get("youtube") and not c.get("needs_reconnect")),
        "os": "windows" if system.WINDOWS else "mac" if system.MAC else "other",
        "version": __version__,
        "data_dir": str(config.DATA_DIR),
    }


@app.get("/")
def index():
    return render_template("index.html", setup=_setup_state(), page="clipper")


@app.get("/setup")
def setup_page():
    return render_template("setup.html", setup=_setup_state(), page="setup")


@app.get("/api/health")
def health():
    return jsonify(app=APP_ID)


@app.get("/api/setup")
def setup_status():
    return jsonify({**_setup_state(), "tools": system.tool_status()})


@app.post("/api/setup/ai-key")
def save_ai_key():
    d = request.json or {}
    provider = (d.get("provider") or "gemini").strip().lower()
    key = "".join((d.get("key") or "").split())  # pasted keys often pick up spaces or line breaks
    if provider not in ("gemini", "openai"):
        return jsonify(error="Choose Gemini or OpenAI."), 400
    if len(key) < 20:
        return jsonify(error="That doesn't look like a full key. Copy the whole key and paste it again."), 400
    try:
        if provider == "gemini":
            from google import genai

            client = genai.Client(api_key=key)  # keep a reference: the request fails if the client is closed early
            next(iter(client.models.list(config={"page_size": 1})), None)
        else:
            from openai import OpenAI

            OpenAI(api_key=key).models.list()
    except Exception as e:
        msg = str(e)
        if any(w in msg for w in ("API key not valid", "API_KEY_INVALID", "Incorrect API key", "401", "invalid_api_key")):
            return jsonify(error="Google/OpenAI says this key isn't valid. Copy it again (the whole key) and paste it."), 400
        return jsonify(error=f"Couldn't check the key. Are you online? ({msg[:160]})"), 400
    name = "GEMINI_API_KEY" if provider == "gemini" else "OPENAI_API_KEY"
    config.save_env({name: key, "LLM_PROVIDER": provider})
    return jsonify(_setup_state())


@app.post("/api/setup/open-data")
def open_data_folder():
    system.open_folder(config.DATA_DIR)
    return jsonify(ok=True)


@app.post("/api/setup/cookies")
def save_cookies():
    f = request.files.get("file")
    raw = f.read() if f else b""
    text = raw.decode("utf-8", errors="replace")
    if "youtube.com" not in text or "\t" not in text:
        return jsonify(error="That file doesn't contain a YouTube sign-in. Export it while you're on youtube.com "
                             "and signed in, then upload the .txt file."), 400
    path = config.DATA_DIR / "youtube_cookies.txt"
    path.write_bytes(raw)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    config.save_env({"YOUTUBE_COOKIES_FILE": "youtube_cookies.txt", "YOUTUBE_COOKIES_BROWSER": None})
    return jsonify(_setup_state())


@app.delete("/api/setup/cookies")
def delete_cookies():
    (config.DATA_DIR / "youtube_cookies.txt").unlink(missing_ok=True)
    config.save_env({"YOUTUBE_COOKIES_FILE": None, "YOUTUBE_COOKIES_BROWSER": None})
    return jsonify(_setup_state())


# ---------- Destination folder ----------

@app.get("/api/destination")
def get_destination():
    return jsonify(path=str(config.get_destination()))


@app.post("/api/destination")
def set_destination():
    path = (request.json or {}).get("path", "").strip()
    if not path:
        return jsonify(error="No folder given."), 400
    try:
        return jsonify(path=str(config.set_destination(path)))
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/destination/choose")
def choose_destination():
    """Open this computer's own folder picker (the app runs on this computer)."""
    current = config.get_destination()
    chosen = system.pick_folder("Choose where to save your clips", current)
    if not chosen:  # user pressed Cancel
        return jsonify(cancelled=True, path=str(current))
    try:
        return jsonify(path=str(config.set_destination(chosen)))
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/destination/open")
def open_destination():
    system.open_folder(config.get_destination())
    return jsonify(ok=True)


# ---------- Jobs ----------

@app.post("/api/jobs")
def create_job():
    url = (request.form.get("url") or "").strip() or None
    file = None
    up = request.files.get("file")
    if up and up.filename:
        file = UPLOADS / f"{uuid.uuid4().hex[:8]}_{secure_filename(up.filename)}"
        up.save(file)
    if not url and not file:
        return jsonify(error="Paste a link or choose a video file."), 400
    if not _setup_state()["ai"]["ready"]:
        return jsonify(error="Add your AI key first: open Setup (top of the page) — it takes 2 minutes."), 400
    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {
        "status": "queued", "log": [], "url": None if file else url, "file": file,
        "clips": max(0, min(int(request.form.get("clips") or 0), 200)),  # 0 = Auto
        "mode": request.form.get("mode", "crop"),
        "captions": request.form.get("captions", "lower"),
        "dest": str(config.get_destination()),
        "source": up.filename if file else url,
    }
    work.put(job_id)
    return jsonify(id=job_id)


def submit_watch_job(url: str, dest: str, title: str) -> str:
    """A clip job started by the channel watcher: same as Create clips with the usual settings."""
    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {"status": "queued", "log": [], "url": url, "file": None, "clips": 0, "mode": "crop",
                    "captions": "lower", "dest": dest, "source": f"Watching: {title}", "watch": True}
    work.put(job_id)
    return job_id


def watch_job_status(job_id: str) -> tuple[str, str | None]:
    job = jobs.get(job_id)
    return (job["status"], job.get("error")) if job else ("missing", None)


@app.get("/api/jobs/latest")
def latest_job():
    """The job to show when the Create clips page opens: one still running, else the last one this session."""
    if not jobs:
        return jsonify(id=None)
    live = [k for k, j in jobs.items() if j["status"] in ("queued", "running")]
    job_id = live[-1] if live else next(reversed(jobs))
    return jsonify(id=job_id, status=jobs[job_id]["status"], source=jobs[job_id].get("source"))


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    job = jobs.get(job_id) or abort(404)
    ahead = sum(1 for j in jobs.values() if j["status"] == "queued") if job["status"] == "queued" else 0
    return jsonify(status=job["status"], log=job["log"], result=job.get("result"),
                   error=job.get("error"), queued_ahead=ahead, source=job.get("source"))


def _clip(run_id: str, index: int) -> dict:
    run = pipeline.load_run(run_id) or abort(404)
    clip = next((c for c in run["clips"] if c["index"] == index), None) or abort(404)
    return clip


@app.get("/media/<run_id>/<int:index>")
def media(run_id, index):
    path = Path(_clip(run_id, index)["path"])
    if not path.exists():
        abort(404, "The video was moved or deleted from the destination folder.")
    return send_file(path, mimetype="video/mp4", conditional=True,
                     as_attachment=request.args.get("dl") == "1", download_name=path.name)


# ---------- YouTube scheduler ----------

@app.get("/scheduler")
def scheduler_page():
    return render_template("scheduler.html", setup=_setup_state(), page="scheduler")


def _channel_view(ch: dict) -> dict:
    q = scheduler.queue(ch)
    times = scheduler.plan(ch, min(len(q), 10)) if ch["privacy"] == "public" else []
    nxt = [{"file": p.name, "title": youtube.read_details(p)["title"],
            "publish_at": times[i] if i < len(times) else None} for i, p in enumerate(q[:10])]
    upcoming = sorted(scheduler.awaiting_live(ch), key=lambda h: h.get("publish_at") or 0)
    hidden = {"hashes", "failures"}
    with scheduler._lock:
        allow = scheduler.allowance(scheduler._load(), ch)
    return {**{k: v for k, v in ch.items() if k not in hidden}, "queue_count": len(q), "queue": nxt,
            "history": ch["history"][:15], "posted_count": len(ch["hashes"]),
            "scheduled": upcoming[:30], "scheduled_count": len(upcoming),
            "scheduled_until": upcoming[-1]["publish_at"] if upcoming else None,
            "posted_today": scheduler.posted_today(ch), "in_window": scheduler.in_window(ch),
            "uploading": scheduler.live.get(ch["id"]),
            "skipped": [k for k, n in ch["failures"].items() if n >= scheduler.MAX_FAILURES],
            "folder_exists": Path(ch["folder"]).is_dir(), "allowance": allow}


def _guard(fn):
    try:
        return jsonify(fn())
    except KeyError as e:
        return jsonify(error=str(e).strip("'")), 404
    except (ValueError, OSError, youtube.AuthError) as e:
        return jsonify(error=str(e)), 400


@app.get("/api/channels")
def list_channels():
    with scheduler._lock:
        state = scheduler._load()
    return jsonify(channels=[_channel_view(c) for c in state["channels"]],
                   uploads_today=scheduler.uploads_today(state), daily_uploads=scheduler.daily_uploads(state),
                   quota_resets=scheduler._next_quota_reset(),
                   client_secret=youtube.client_secret_ok(), redirect_uri=youtube.REDIRECT_URI,
                   destination=str(config.get_destination()))


@app.post("/api/channels")
def add_channel():
    d = request.json or {}
    return _guard(lambda: _channel_view(scheduler.add_channel(d.get("name", ""), d.get("folder") or None)))


@app.patch("/api/channels/<cid>")
def edit_channel(cid):
    return _guard(lambda: _channel_view(scheduler.update_settings(cid, request.json or {})))


@app.delete("/api/channels/<cid>")
def delete_channel(cid):
    return _guard(lambda: scheduler.remove_channel(cid) or {"ok": True})


@app.post("/api/channels/<cid>/folder/choose")
def choose_channel_folder(cid):
    def go():
        ch = scheduler.get(cid)
        chosen = system.pick_folder(f"Choose the folder for {ch['name']}", Path(ch["folder"]))
        return _channel_view(scheduler.set_folder(cid, chosen) if chosen else ch)
    return _guard(go)


@app.post("/api/channels/<cid>/folder/open")
def open_channel_folder(cid):
    return _guard(lambda: system.open_folder(scheduler.get(cid)["folder"]) or {"ok": True})


@app.post("/api/channels/<cid>/use")
def use_channel_folder(cid):
    """Send new clips from the clipper straight into this channel's folder."""
    return _guard(lambda: {"path": str(config.set_destination(scheduler.get(cid)["folder"]))})


@app.post("/api/channels/<cid>/post-now")
def post_now(cid):
    count = (request.get_json(silent=True) or {}).get("count")
    return _guard(lambda: _channel_view(scheduler.post_now(cid, int(count) if count else None)))


@app.post("/api/channels/<cid>/disconnect")
def disconnect_channel(cid):
    return _guard(lambda: _channel_view(scheduler.disconnect(cid)))


@app.get("/api/watch")
def list_watched():
    return jsonify(watcher.view() | {"ai_ready": _setup_state()["ai"]["ready"]})


@app.post("/api/watch")
def add_watched():
    data = request.get_json(force=True)
    try:
        return jsonify(watcher.add_source(data.get("url", ""), data.get("target", "")))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # couldn't read the channel from YouTube
        traceback.print_exc()
        return jsonify(error=f"Couldn't read that channel from YouTube. {friendly_error(e)}"), 400


@app.patch("/api/watch/<sid>")
def edit_watched(sid):
    return _guard(lambda: watcher.update_source(sid, request.get_json(force=True)))


@app.delete("/api/watch/<sid>")
def remove_watched(sid):
    return _guard(lambda: watcher.remove_source(sid) or {"ok": True})


@app.post("/api/watch/check")
def check_watched():
    threading.Thread(target=watcher.check, daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/client-secret")
def upload_client_secret():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose the JSON file you downloaded from Google Cloud."), 400
    return _guard(lambda: youtube.save_client_secret(f.read()) or {"ok": True})


@app.get("/oauth/start/<cid>")
def oauth_start(cid):
    try:
        scheduler.get(cid)
        return redirect(youtube.auth_url(cid))
    except Exception as e:
        return redirect(f"/scheduler?error={quote(str(e))}")


@app.get("/oauth/callback")
def oauth_callback():
    if request.args.get("error"):
        return redirect(f"/scheduler?error={quote('Google sign-in was cancelled: ' + request.args['error'])}")
    try:
        # Google redirects to 127.0.0.1; rebuild the URL it was sent to so the token exchange matches.
        url = youtube.REDIRECT_URI + "?" + request.query_string.decode()
        cid, info = youtube.finish_auth(request.args.get("state", ""), url)
        scheduler.connected(cid, info)
        return redirect(f"/scheduler?connected={quote(info['title'] or '')}")
    except Exception as e:
        traceback.print_exc()
        return redirect(f"/scheduler?error={quote(str(e))}")


if __name__ == "__main__":
    port = int(os.environ["PORT"])
    url = f"http://127.0.0.1:{port}"
    if scheduler.start():  # only the copy that runs the scheduler watches channels
        watcher.start(submit_watch_job, watch_job_status, ready=lambda: _setup_state()["ai"]["ready"])

    def _prefetch_speech_model():
        """Fetch the speech model (used for captions) in the background on first start, so the first clip
        job doesn't stop to download it. Does nothing once it's on this computer."""
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        try:
            from faster_whisper import download_model

            download_model(config.WHISPER_MODEL)
        except Exception as e:  # offline etc.: it will be fetched when first needed
            print(f"  (Speech model not downloaded yet: {str(e)[:120]})", flush=True)

    threading.Thread(target=_prefetch_speech_model, daemon=True).start()
    print(f"\n  Clipping Tool {__version__} is running at {url}\n  Keep this window open while you use it. "
          f"Close it to stop the tool.\n", flush=True)
    if "--open" in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    import logging

    import flask.cli

    flask.cli.show_server_banner = lambda *a, **k: None  # hide Flask's "development server" warning
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # and the line-per-request log
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
