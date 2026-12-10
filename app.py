#!/usr/bin/env python3
"""Local web app: paste a YouTube link or upload a video, get captioned Shorts back."""
import queue
import subprocess
import threading
import traceback
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file
from werkzeug.utils import secure_filename

from clipper import config, pipeline, source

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
            job.update(status="error", error=str(e) or e.__class__.__name__)


threading.Thread(target=worker, daemon=True).start()


@app.get("/")
def index():
    return render_template("index.html")


# ---------- First-run setup: each person's own Gemini key + YouTube cookies ----------

@app.get("/api/setup")
def setup_status():
    return jsonify(config.setup_status())


@app.post("/api/setup")
def save_setup():
    key = (request.form.get("gemini_key") or "").strip()
    cookies = request.files.get("cookies")
    if key:
        try:  # check the key works before saving it
            from google import genai
            client = genai.Client(api_key=key)
            next(iter(client.models.list()))
        except Exception as e:
            bad = "API_KEY_INVALID" in str(e) or "INVALID_ARGUMENT" in str(e)
            msg = "Check that you copied the whole key." if bad else f"({str(e)[:150]})"
            return jsonify(error=f"Gemini didn't accept that key. {msg}"), 400
        config.save_gemini_key(key)
    if cookies and cookies.filename:
        data = cookies.read()
        text = data.decode("utf-8", "ignore")
        if "youtube.com" not in text or "\t" not in text:
            return jsonify(error="That doesn't look like a YouTube cookies.txt file. Export it while on "
                                 "youtube.com, signed in."), 400
        config.save_cookies(data)
        source.YDL_BASE.pop("cookiesfrombrowser", None)
        source.YDL_BASE["cookiefile"] = config.YOUTUBE_COOKIES_FILE
    return jsonify(config.setup_status())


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
    """Open the macOS folder picker (the server runs on this Mac)."""
    current = config.get_destination()
    script = ('tell application "System Events" to activate\n'
              'set f to choose folder with prompt "Choose where to save your clips"'
              + (f' default location (POSIX file "{current}")' if current.exists() else "") +
              '\nreturn POSIX path of f')
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:  # user pressed Cancel
        return jsonify(cancelled=True, path=str(current))
    try:
        return jsonify(path=str(config.set_destination(r.stdout.strip())))
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/destination/open")
def open_destination():
    subprocess.run(["open", str(config.get_destination())])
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
    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {
        "status": "queued", "log": [], "url": None if file else url, "file": file,
        "clips": max(0, min(int(request.form.get("clips") or 0), 200)),  # 0 = Auto
        "mode": request.form.get("mode", "crop"),
        "captions": request.form.get("captions", "lower"),
        "dest": str(config.get_destination()),
    }
    work.put(job_id)
    return jsonify(id=job_id)


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    job = jobs.get(job_id) or abort(404)
    ahead = sum(1 for j in jobs.values() if j["status"] == "queued") if job["status"] == "queued" else 0
    return jsonify(status=job["status"], log=job["log"], result=job.get("result"),
                   error=job.get("error"), queued_ahead=ahead)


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


if __name__ == "__main__":
    print("Clipping Tool running at http://127.0.0.1:5050")
    app.run(host="127.0.0.1", port=5050, debug=False, threaded=True)
