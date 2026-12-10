"""Hashtags for videos that arrive in a channel folder without any.

If a video has no .txt next to it, or its .txt has no hashtags, the AI watches the video and picks hashtags that
are trending right now for that topic (it can search Google for what's current). The result is saved in the
video's .txt, so it's generated once and you can see or edit it before the upload. #shorts #shortvideo #viral
are always included. If the AI isn't set up or fails, those three are still added, so an upload never waits on it.
"""
import json
import re
import time
import traceback
from pathlib import Path

from . import config, system

ALWAYS = ["shorts", "shortvideo", "viral"]
MAX_TAGS = 15

_PROMPT = """You pick hashtags for a YouTube Short.

Video title: {title}

Watch the video{and_search}. Then give {n} hashtags that people are using RIGHT NOW for this exact topic
(the game, person, show, sport, event, or niche in the video), mixing:
- a few broad, high-traffic ones for the topic
- several specific ones that match what happens in this clip
- any currently trending tag that genuinely fits
Only real hashtags people search for. No spaces inside a tag, no punctuation, no made-up tags, and do NOT include
#shorts, #shortvideo or #viral (they're added separately).

Reply with only JSON: {{"hashtags": ["#example", "#another"]}}"""


def ensure(video: Path, details: dict) -> dict:
    """Return the video's details with hashtags, writing generated ones into its .txt when it had none."""
    if details.get("tags"):
        return details
    generated: list[str] = []
    try:
        generated = generate(video, details.get("title") or video.stem)
    except Exception:  # never block an upload on this; the three standard tags still go on
        traceback.print_exc()
    tags = _merge(ALWAYS, generated)
    _save(video, details, tags)
    from . import youtube

    return youtube.read_details(video)


def _merge(*lists) -> list[str]:
    seen, out = set(), []
    for lst in lists:
        for t in lst:
            t = re.sub(r"[^\w]", "", str(t).lstrip("#"))
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return out[:MAX_TAGS + len(ALWAYS)]


def _save(video: Path, details: dict, tags: list[str]) -> None:
    """Write the hashtags into the video's .txt in the clipper's format (hashtags end the description too)."""
    line = " ".join(f"#{t}" for t in tags)
    txt = Path(details["details_file"]) if details.get("details_file") else video.with_suffix(".txt")
    old = txt.read_text(encoding="utf-8", errors="replace") if txt.exists() else ""
    has_sections = re.search(r"(?m)^(TITLE|DESCRIPTION|HASHTAGS):\s*$", old)
    if old.strip() and not has_sections:  # free text someone wrote: keep it, add the sections below it
        text = f"{old.rstrip()}\n\nDESCRIPTION:\n{line}\n\nHASHTAGS:\n{line}\n"
    else:
        title = details.get("title") or video.stem
        desc = (details.get("description") or "").strip()
        desc = f"{desc}\n\n{line}" if desc else line
        text = f"TITLE:\n{title}\n\nDESCRIPTION:\n{desc}\n\nHASHTAGS:\n{line}\n"
    txt.write_text(text, encoding="utf-8")


# ---------- Asking the AI ----------

def generate(video: Path, title: str) -> list[str]:
    provider = config.llm_provider()  # raises if no AI key is set up
    if provider == "gemini":
        return _gemini(video, title)
    from pydantic import BaseModel

    from . import highlights

    class Tags(BaseModel):
        hashtags: list[str]

    prompt = _PROMPT.format(title=title, and_search="", n=MAX_TAGS).replace(
        "Watch the video. ", "You can't see the video; go by the title. ")
    ask = {"openai": highlights._ask_openai, "claude": highlights._ask_claude}[provider]
    res = ask("You are a YouTube Shorts growth expert.", prompt, Tags)
    return list(res.hashtags)


def _gemini(video: Path, title: str) -> list[str]:
    from google import genai
    from google.genai import types

    from . import highlights

    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=highlights.GEMINI_TIMEOUT_MS))
    uploaded = None
    try:
        try:  # let Gemini watch the clip itself (Shorts are small, this takes seconds)
            uploaded = client.files.upload(file=str(_small_copy(video)), config={"mime_type": "video/mp4"})
            deadline = time.time() + 180
            while uploaded.state and uploaded.state.name == "PROCESSING" and time.time() < deadline:
                time.sleep(3)
                uploaded = client.files.get(name=uploaded.name)
            if not uploaded.state or uploaded.state.name != "ACTIVE":
                uploaded = None
        except Exception:
            traceback.print_exc()
            uploaded = None

        model = highlights._gemini_model or config.GEMINI_MODEL
        for search in (True, False):  # Google Search finds what's trending today; retry without it if refused
            prompt = _PROMPT.format(title=title, n=MAX_TAGS,
                                    and_search=" and search Google for what's trending now" if search else "")
            if not uploaded:
                prompt = prompt.replace("Watch the video", "You can't see the video; go by the title")
            contents = ([uploaded] if uploaded else []) + [prompt]
            cfg = types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())] if search else None,
                media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW)
            try:
                resp = client.models.generate_content(model=model, contents=contents, config=cfg)
            except Exception as e:
                if getattr(e, "code", None) == 404:
                    model = highlights._newest_gemini_flash(client) or model
                if search:
                    continue
                raise
            tags = _parse(resp.text or "")
            if tags:
                return tags
        return []
    finally:
        if uploaded:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass
        for f in Path(__import__("tempfile").gettempdir()).glob(f"cliptags_{abs(hash(str(video)))}.mp4"):
            f.unlink(missing_ok=True)


def _small_copy(video: Path) -> Path:
    """A ~1-2 MB low-res copy: plenty for the AI to see the topic, and it uploads in seconds instead of minutes."""
    import subprocess
    import tempfile

    out = Path(tempfile.gettempdir()) / f"cliptags_{abs(hash(str(video)))}.mp4"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-t", "90",
                        "-vf", "scale=-2:360", "-r", "8", "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
                        "-c:a", "aac", "-ac", "1", "-b:a", "48k", str(out)], check=True, timeout=120,
                       **system.NO_WINDOW)
        return out
    except Exception:
        traceback.print_exc()
        return video


def _parse(text: str) -> list[str]:
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return [str(t) for t in json.loads(m.group(0)).get("hashtags", [])]
        except (ValueError, AttributeError):
            pass
    return re.findall(r"#(\w+)", text)
