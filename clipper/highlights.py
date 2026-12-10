"""Use an AI model to pick the most engaging 40–60s moments and write YouTube titles, descriptions and hashtags.

For YouTube links with Gemini, the model *watches* the video online (in parts) alongside the transcript,
so nothing has to be downloaded to find the highlights."""
import math
import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

from . import config
from .transcribe import _sentences

WINDOW = 1800  # Gemini watches long videos in 30-minute parts
PARALLEL = 4
# Gemini rejects YouTube video offsets past ~16h40m (measured: 16.5h works, 17h returns 400 INVALID_ARGUMENT).
GEMINI_VIDEO_MAX = 60_000
GEMINI_TIMEOUT_MS = 300_000  # a stuck request falls back instead of freezing the job
PER_PART_MAX = 15  # most clips Gemini may return from one 30-minute part
AUTO_CAP = 200  # safety cap for Auto mode


class Scores(BaseModel):
    """Viral-potential rubric: five criteria, 0-20 points each, added up to a 0-100 score."""
    hook: int = Field(description="0-20: how hard the first 3 seconds stop the scroll")
    emotion: int = Field(description="0-20: intensity of emotion/energy (laughter, shock, rage, hype, tension, heart)")
    standalone: int = Field(description="0-20: how well a viewer with zero context understands it")
    payoff: int = Field(description="0-20: how satisfying the ending is (punchline, reveal, big reaction, conclusion)")
    shareability: int = Field(description="0-20: would people rewatch, comment, quote it or send it to a friend")


class _ClipText(BaseModel):
    title: str = Field(description="YouTube Shorts title, max 70 characters, curiosity-driven, no hashtags")
    description: str = Field(description="2-3 sentence YouTube description / post caption for the clip")
    hashtags: list[str] = Field(description="5-8 relevant hashtags, each starting with #, always including #Shorts")
    hook: str = Field(description="One short line explaining why this moment will hold viewers")
    scores: Scores


class ClipIdea(_ClipText):
    start_id: int = Field(description="ID of the first transcript line of the clip")
    end_id: int = Field(description="ID of the last transcript line of the clip (inclusive)")


class ClipPlan(BaseModel):
    clips: list[ClipIdea]


class TimedClipIdea(_ClipText):
    start_seconds: float = Field(description="Clip start, in seconds from the start of the FULL video")
    end_seconds: float = Field(description="Clip end, in seconds from the start of the FULL video")


class TimedClipPlan(BaseModel):
    clips: list[TimedClipIdea]


SYSTEM = """You are an expert short-form video editor who turns long videos into viral YouTube Shorts.

{source}

What makes a good clip:
- It starts with a hook in the first 2-3 seconds (a bold claim, question, surprising fact, conflict, big reaction,
  or punchline) — never start mid-thought or on filler like "so", "and", "um".
- It is self-contained: a viewer with no context understands it and it ends on a payoff, conclusion or punchline,
  not mid-sentence.
- It has emotion, insight, humor, controversy, a story, hype, or practical value.
- Clips must not overlap each other.

Score every clip with this rubric (0-20 points each; the total out of 100 is its viral score):
- hook: do the first 3 seconds stop someone scrolling? (20 = instant shock/laugh/bold claim; 5 = slow start)
- emotion: how intense is the emotion or energy? (screaming hype, genuine shock, big laugh, rage, heartfelt)
- standalone: does it make sense with zero context about the stream/video?
- payoff: does it end on a punchline, reveal, big reaction or clear conclusion?
- shareability: would people rewatch it, comment, quote it, or send it to a friend? Is it meme-able or about a
  trending topic?
Be strict and consistent — the same scale is used across every part of the video, so scores must be
comparable. Most ordinary moments total 30-60. 70+ means a clearly strong Short; 85+ is rare and exceptional.

Timing is strict: each clip must be between {min_s:.0f} and {max_s:.0f} seconds long. Use the timestamps to check.

For each clip also write a YouTube Shorts title, a description/caption, and hashtags, in the same language as
the video. Order clips from best to worst."""

SRC_TRANSCRIPT = ("You receive a timestamped transcript split into numbered lines. Pick the strongest standalone "
                  "moments and return them as ranges of line IDs.")
SRC_VIDEO_TRANSCRIPT = ("You are WATCHING the video and also receive its timestamped transcript split into numbered "
                        "lines. Use what you see and hear (reactions, action, visuals, laughter, tone) as well as the "
                        "words. Return each clip as a range of line IDs.")
SRC_VIDEO_ONLY = ("You are WATCHING the video. Use what you see and hear. Return each clip's start and end time in "
                  "seconds measured from the start of the FULL video.")


def _fmt(t: float) -> str:
    h, rem = divmod(int(t), 3600)
    return f"{h}:{rem // 60:02d}:{t % 60:05.2f}" if h else f"{rem // 60:02d}:{t % 60:05.2f}"


def _lines(sentences) -> str:
    return "\n".join(f"[{s['id']}] {_fmt(s['s'])}-{_fmt(s['e'])} {s['text']}" for s in sentences)


# ---------- Entry points ----------

def find_highlights(transcript: dict, video_title: str, max_clips: int, progress=None) -> list[dict]:
    """Transcript-only highlight search (used for uploaded files). max_clips=0 means Auto."""
    sentences = transcript["sentences"]
    provider = config.llm_provider()
    if progress:
        progress(f"Finding the best moments with {provider.capitalize()}…")
    k = 50 if not max_clips else max_clips
    plan = _ask_text(provider, SRC_TRANSCRIPT,
                     _user_prompt(video_title, k, _lines(sentences), auto=not max_clips), ClipPlan)
    return _finalize(_from_ids(plan.clips, sentences, transcript["words"]), max_clips)


def find_highlights_youtube(url: str, info: dict, words: list[dict] | None, max_clips: int,
                            progress=None) -> list[dict]:
    """Gemini watches the YouTube video online (in parts) with the transcript as a timing guide."""
    provider = config.llm_provider()
    duration = float(info.get("duration") or 0)
    title = info.get("title") or "video"
    sentences = _sentences(words) if words else None

    if provider != "gemini":  # only Gemini can watch YouTube links; others read the transcript
        if not words:
            raise ValueError("This video has no captions. Use a Gemini key (it can watch the video) or upload the file.")
        return find_highlights({"sentences": sentences, "words": words}, title, max_clips, progress)

    n_parts = max(1, math.ceil(duration / WINDOW - 0.33))  # fold a short tail into the last part
    edges = [i * duration / n_parts for i in range(n_parts + 1)]
    # Auto (max_clips=0): every moment above the viral bar, from every part — longer videos give more clips.
    per_part = PER_PART_MAX if not max_clips else min(PER_PART_MAX, max(2, math.ceil(max_clips / n_parts) + 1))
    auto = not max_clips
    done = [0]

    def transcript_only(part_sents, where):
        plan = _ask_gemini(SRC_TRANSCRIPT, _user_prompt(title, per_part, _lines(part_sents), where, auto), ClipPlan)
        return _from_ids(plan.clips, sentences, words)

    def part(i):
        a, b = edges[i], edges[i + 1]
        where = (f"You are reviewing part {i + 1} of {n_parts} of the video, from {_fmt(a)} to {_fmt(b)}. "
                 f"Only pick clips inside this part.") if n_parts > 1 else ""
        part_sents = [s for s in sentences if a - 1 <= s["s"] < b] if sentences else None
        found = []
        try:
            if part_sents is not None and len(part_sents) < 3:
                found = []  # (almost) no speech in this part
            elif b > GEMINI_VIDEO_MAX:
                # Gemini can't watch this far into a YouTube video: use the transcript (if any).
                found = transcript_only(part_sents, where) if part_sents else []
            elif part_sents is not None:
                try:
                    plan = _ask_gemini(SRC_VIDEO_TRANSCRIPT,
                                       _user_prompt(title, per_part, _lines(part_sents), where, auto),
                                       ClipPlan, video=(url, a, b))
                    found = _from_ids(plan.clips, sentences, words)
                except Exception as e:
                    if _is_fatal(e):
                        raise
                    # Watching failed (timeout, private video, daily video quota…): read the transcript.
                    if progress:
                        progress(f"Couldn't watch part {i + 1} ({_short(e)}); using its transcript instead.")
                    found = transcript_only(part_sents, where)
            else:
                plan = _ask_gemini(SRC_VIDEO_ONLY, _user_prompt(title, per_part, None, where, auto),
                                   TimedClipPlan, video=(url, a, b))
                found = _from_times(plan.clips, a, b)
        except Exception as e:
            if _is_fatal(e):
                raise
            # Don't let one bad part stop the whole job.
            info["_watch_failures"] = info.get("_watch_failures", 0) + 1
            if progress:
                progress(f"Skipped part {i + 1} ({_short(e)}).")
        done[0] += 1
        if progress:
            progress(f"Gemini reviewing the video… {done[0]}/{n_parts} parts done")
        return found

    if duration > GEMINI_VIDEO_MAX and progress:
        progress(f"Gemini can watch the first {GEMINI_VIDEO_MAX / 3600:.1f} hours of a YouTube video; "
                 f"the rest is reviewed from the transcript.")
    if progress:
        progress(f"Gemini reviewing the video… 0/{n_parts} parts done")
    with ThreadPoolExecutor(PARALLEL) as pool:
        candidates = [c for found in pool.map(part, range(n_parts)) for c in found]
    candidates.sort(key=lambda c: -c["score"])
    return _finalize(candidates, max_clips)


# ---------- Helpers ----------

def _user_prompt(title, k, lines, where="", auto=False) -> str:
    if auto:
        ask = (f"Return EVERY moment that genuinely scores {config.MIN_VIRAL_SCORE} or more out of 100 on the rubric "
               f"(at most {k}). If no moment reaches that bar, return an empty list — don't pad with weak clips.")
    else:
        ask = f"Find up to {k} highlight clips (fewer if there aren't that many genuinely strong moments)."
    p = f"Video title: {title}\n{where}\n\n{ask}"
    if lines:
        p += f"\n\n<transcript>\n{lines}\n</transcript>"
    return p


def _system(src: str) -> str:
    return SYSTEM.format(source=src, min_s=config.MIN_CLIP, max_s=config.MAX_CLIP)


def _is_fatal(e: Exception) -> bool:
    """Errors where retrying without video won't help (bad key, etc.)."""
    code = getattr(e, "code", None)
    return code in (401,) or "API key" in str(e)


def _short(e: Exception) -> str:
    return re.sub(r"\s+", " ", str(e))[:120]


def _tags(raw: list[str]) -> list[str]:
    tags = [t if t.startswith("#") else f"#{t}" for t in (h.replace(" ", "") for h in raw) if t]
    if "#shorts" not in {t.lower() for t in tags}:
        tags.append("#Shorts")
    return tags


def _clip(idea: _ClipText, start: float, end: float) -> dict:
    parts = {k: max(0, min(20, int(v))) for k, v in idea.scores.model_dump().items()}
    return {"start": start, "end": end, "title": idea.title.strip(), "description": idea.description.strip(),
            "hashtags": _tags(idea.hashtags), "hook": idea.hook, "score": sum(parts.values()),
            "score_parts": parts}


def _from_ids(ideas, sentences, words) -> list[dict]:
    out = []
    for idea in ideas:
        start, end = _fit_range(sentences, words, idea.start_id, idea.end_id)
        if start is not None:
            out.append(_clip(idea, start, end))
    return out


def _from_times(ideas, a: float, b: float) -> list[dict]:
    out = []
    for idea in ideas:
        s, e = float(idea.start_seconds), float(idea.end_seconds)
        if s < a - 5 and s + (b - a) <= b:  # model answered relative to the part: shift to full-video time
            s, e = s + a, e + a
        s = max(a, min(s, b - config.MIN_CLIP))
        e = min(max(e, s + config.MIN_CLIP), s + config.MAX_CLIP, b)
        if e - s >= config.MIN_CLIP - 1:
            out.append(_clip(idea, round(s, 2), round(e, 2)))
    return out


def _finalize(candidates: list[dict], max_clips: int) -> list[dict]:
    """Best first, no overlaps. max_clips=0 (Auto): keep every clip at or above the viral bar."""
    candidates = sorted(candidates, key=lambda c: -c["score"])
    if not max_clips:
        candidates = [c for c in candidates if c["score"] >= config.MIN_VIRAL_SCORE]
        max_clips = AUTO_CAP
    clips, used = [], []
    for c in candidates:
        if any(c["start"] < u_e and c["end"] > u_s for u_s, u_e in used):
            continue
        used.append((c["start"], c["end"]))
        clips.append(c)
        if len(clips) >= max_clips:
            break
    return clips


# ---------- Providers ----------

def _ask_text(provider, src, user, schema):
    if provider == "gemini":
        return _ask_gemini(src, user, schema)
    return {"openai": _ask_openai, "claude": _ask_claude}[provider](_system(src), user, schema)


_gemini_model = None


def _ask_gemini(src: str, user: str, schema, video=None):
    global _gemini_model
    from google import genai
    from google.genai import errors, types

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    cfg = types.GenerateContentConfig(
        system_instruction=_system(src),
        response_mime_type="application/json",
        response_schema=schema,
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if video else None,
        http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )
    if video:
        url, a, b = video
        contents = types.Content(role="user", parts=[
            types.Part(file_data=types.FileData(file_uri=url),
                       video_metadata=types.VideoMetadata(start_offset=f"{int(a)}s", end_offset=f"{math.ceil(b)}s")),
            types.Part(text=user),
        ])
    else:
        contents = user

    model = _gemini_model or config.GEMINI_MODEL
    try:
        resp = client.models.generate_content(model=model, contents=contents, config=cfg)
    except errors.ClientError as e:
        fallback = _newest_gemini_flash(client) if e.code == 404 else None
        if not fallback or fallback == model:
            raise
        # The configured model was retired: switch to the newest plain "gemini-X.Y-flash".
        _gemini_model = fallback
        resp = client.models.generate_content(model=fallback, contents=contents, config=cfg)
    if resp.parsed is None:
        return schema.model_validate_json(resp.text)
    return resp.parsed


def _newest_gemini_flash(client) -> str | None:
    best, best_ver = None, ()
    for m in client.models.list():
        name = (m.name or "").removeprefix("models/")
        match = re.fullmatch(r"gemini-(\d+(?:\.\d+)*)-flash", name)
        if match and "generateContent" in (m.supported_actions or []):
            ver = tuple(int(x) for x in match.group(1).split("."))
            if ver > best_ver:
                best, best_ver = name, ver
    return best


def _ask_openai(system: str, user: str, schema):
    from openai import OpenAI

    resp = OpenAI(api_key=config.OPENAI_API_KEY).responses.parse(
        model=config.OPENAI_MODEL, instructions=system, input=user, text_format=schema,
    )
    if resp.output_parsed is None:
        raise RuntimeError("OpenAI returned no usable answer (it may have refused).")
    return resp.output_parsed


def _ask_claude(system: str, user: str, schema):
    import anthropic

    resp = anthropic.Anthropic().beta.messages.parse(
        model=config.CLAUDE_MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={"effort": "high"},
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined to analyse this video.")
    return resp.parsed_output


def _fit_range(sentences, words, start_id, end_id):
    """Turn a line-ID range into exact (start, end) seconds that respect MIN/MAX clip length,
    adjusting by whole lines first and falling back to word boundaries."""
    n = len(sentences)
    if not (0 <= start_id < n):
        return None, None
    end_id = max(start_id, min(end_id, n - 1))
    lo, hi = config.MIN_CLIP, config.MAX_CLIP

    def dur(a, b):
        return sentences[b]["e"] - sentences[a]["s"]

    # Too long: drop lines from the end.
    while end_id > start_id and dur(start_id, end_id) > hi:
        end_id -= 1
    # Too short: add lines at the end (then at the start) while we stay under max.
    while dur(start_id, end_id) < lo and end_id + 1 < n and dur(start_id, end_id + 1) <= hi:
        end_id += 1
    while dur(start_id, end_id) < lo and start_id > 0 and dur(start_id - 1, end_id) <= hi:
        start_id -= 1

    start = max(0.0, sentences[start_id]["s"] - 0.15)
    end = sentences[end_id]["e"] + 0.35

    if end - start > hi:  # a single very long line: cut at the last word that fits
        fit = [w for w in words if start <= w["s"] and w["e"] <= start + hi - 0.3]
        if fit:
            end = fit[-1]["e"] + 0.3
    if end - start < lo:  # still short (e.g. end of video): extend to the minimum length if possible
        if start + lo > words[-1]["e"] + 1.0:
            return None, None
        end = start + lo
    return round(start, 2), round(end, 2)
