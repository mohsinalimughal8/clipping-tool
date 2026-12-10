"""End-to-end: source -> highlights -> captioned vertical Shorts + upload text.

YouTube links are reviewed online (Gemini watches the video, YouTube's transcript is fetched) and only the
chosen clip sections are downloaded. Uploaded files are transcribed locally."""
import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import captions, config, highlights, render, source, transcribe

PAD = 1.0  # extra seconds downloaded on each side of a clip


def _none_found(max_clips: int) -> str:
    if not max_clips:
        return (f"No moment scored {config.MIN_VIRAL_SCORE}+ out of 100. Pick a number of clips instead of Auto "
                f"to get the best available moments anyway.")
    return "The AI didn't find any suitable 40–60s moments."


def _slug(text: str, n: int = 50) -> str:
    s = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[\s_-]+", "-", s)[:n].strip("-") or "clip"


def run(url: str | None = None, file: Path | None = None, max_clips: int = 5, mode: str = "crop",
        caption_position: str = "lower", progress=print, dest: str | Path | None = None) -> dict:
    """dest: folder that receives the finished videos (defaults to the remembered destination)."""
    if bool(url) == bool(file):
        raise ValueError("Give either a URL or a file.")
    config.llm_provider()  # fail fast if no AI key is configured
    dest = Path(dest).expanduser() if dest else config.get_destination()
    dest.mkdir(parents=True, exist_ok=True)
    if url:
        return _run_url(url, max_clips, mode, caption_position, progress, dest)
    return _run_file(Path(file), max_clips, mode, caption_position, progress, dest)


def _run_url(url, max_clips, mode, caption_position, progress, dest):
    progress("Reading video details from YouTube…")
    info = source.youtube_info(url)
    title, duration = info.get("title") or "video", float(info.get("duration") or 0)
    if info.get("is_live") or not duration:
        raise ValueError("Live streams can't be clipped until they've finished.")
    if duration < config.MIN_CLIP:
        raise ValueError(f"Video is only {duration:.0f}s — too short to clip.")
    progress(f"“{title}” — {duration / 3600:.1f} hours" if duration >= 3600 else f"“{title}” — {duration / 60:.0f} min")

    progress("Fetching YouTube's subtitles (no download)…")
    try:
        words = source.youtube_transcript(info)
    except Exception as e:  # subtitles are a timing aid, never a reason to stop
        source.log_error(info, f"subtitles: {e!r}")
        words = None

    page = info.get("webpage_url") or url
    is_youtube = info.get("extractor_key") == "Youtube"
    # Gemini watches YouTube videos online, so it doesn't need the audio downloaded first. Download and transcribe
    # the audio only when nothing else can read the video: another AI, another site, or past Gemini's watch limit.
    gemini_watches = is_youtube and config.llm_provider() == "gemini" and duration <= highlights.GEMINI_VIDEO_MAX

    def local_transcript():
        audio = source.youtube_audio(info, progress)
        return transcribe.transcribe(audio, duration, progress)["words"] or None

    if not words and not gemini_watches:
        words = local_transcript()
    elif not words:
        progress("No subtitles on this video, so Gemini will watch and listen to it directly (nothing is downloaded).")

    if is_youtube:
        picks = highlights.find_highlights_youtube(page, info, words, max_clips, progress)
        if not picks and not words and gemini_watches and info.get("_watch_failures"):
            # Watching didn't work out (e.g. the free plan's daily video allowance): read a transcript instead.
            progress("Gemini couldn't watch this video, so the tool will read it from the audio instead.")
            words = local_transcript()
            if words:
                picks = highlights.find_highlights_youtube(page, info, words, max_clips, progress)
    else:  # other sites: Gemini can't watch them, so pick from the transcript
        if not words:
            raise ValueError("No speech found in this video.")
        picks = highlights.find_highlights({"sentences": transcribe._sentences(words), "words": words},
                                           title, max_clips, progress)
    if not picks:
        raise ValueError(_none_found(max_clips))

    out = _Out(title, dest)
    n = len(picks)

    def make(i, clip):
        a = max(0.0, clip["start"] - PAD)
        b = min(duration, clip["end"] + PAD)
        section = source.download_section(page, info, a, b, progress)
        sec_info = source.probe(section)
        progress(f"Clip {i}/{n}: captioning and rendering…")
        sec_words = transcribe.transcribe(section, sec_info["duration"])["words"]
        return _make_clip(i, clip, section, sec_info, sec_words, clip["start"] - a, clip["end"] - a,
                          out, mode, caption_position)

    results, failed, blocked = {}, [], False
    for i, clip in enumerate(picks, 1):
        progress(f"Clip {i}/{n}: downloading just this part…")
        if i > 1:
            time.sleep(3)  # pace requests so YouTube doesn't flag them
        try:
            results[i] = make(i, clip)
        except source.BotCheckError as e:
            # Keep what's done; more requests now would only make the block worse.
            progress(f"Stopped at clip {i}: {e}")
            if not results:
                raise
            blocked = True
            break
        except Exception as e:
            source.log_error(info, f"clip {i} failed: {e!r}")
            progress(f"Clip {i}: failed ({str(e)[:100]}) — will try again at the end.")
            failed.append(i)

    # Second chance for clips that failed (usually a temporary YouTube slowdown).
    if failed and not blocked:
        progress(f"Retrying {len(failed)} clip(s) that failed, after a 60s pause…")
        time.sleep(60)
        for i in failed:
            progress(f"Clip {i}/{n}: retrying download…")
            try:
                results[i] = make(i, picks[i - 1])
            except Exception as e:
                source.log_error(info, f"clip {i} failed again: {e!r}")
                progress(f"Clip {i}: still failing ({str(e)[:100]}), skipped.")
            time.sleep(3)

    missing = n - len(results)
    if missing:
        progress(f"{missing} clip(s) couldn't be made — details in {info['_work'] / 'errors.log'}")
    return _finish(title, url, out, [results[k] for k in sorted(results)], progress)


def _run_file(file, max_clips, mode, caption_position, progress, dest):
    progress("Preparing the video…")
    video, title = source.from_file(file)
    info = source.probe(video)
    if info["duration"] < config.MIN_CLIP:
        raise ValueError(f"Video is only {info['duration']:.0f}s — too short to clip.")

    transcript = transcribe.transcribe(video, info["duration"], progress)
    if not transcript["words"]:
        raise ValueError("No speech found in this video, so there is nothing to caption or select from.")
    picks = highlights.find_highlights(transcript, title, max_clips, progress)
    if not picks:
        raise ValueError(_none_found(max_clips))

    out = _Out(title, dest)
    results = []
    for i, clip in enumerate(picks, 1):
        progress(f"Clip {i}/{len(picks)}: rendering…")
        results.append(_make_clip(i, clip, video, info, transcript["words"], clip["start"], clip["end"],
                                  out, mode, caption_position))
    return _finish(title, str(file), out, results, progress)


class _Out:
    """Where a job's files go: a private work folder (temp files + titles/hashtags) and the user's
    destination folder, which receives only the finished .mp4 videos."""

    def __init__(self, title: str, dest: Path):
        self.run_id = f"{datetime.now():%Y%m%d-%H%M%S}_{_slug(title, 40)}"
        self.work = config.RUNS_DIR / self.run_id
        self.work.mkdir(parents=True, exist_ok=True)
        self.dest = Path(dest).expanduser()
        self.dest.mkdir(parents=True, exist_ok=True)


def _file_name(title: str, folder: Path) -> Path:
    """Readable, safe, unique file name from the clip title, e.g. 'GTA 6 Ending Broke iShowSpeed.mp4'."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", title).strip(" .") or "clip"
    name = re.sub(r"\s+", " ", name)[:80].strip()
    path, n = folder / f"{name}.mp4", 2
    while path.exists() or path.with_suffix(".txt").exists():
        path, n = folder / f"{name} ({n}).mp4", n + 1
    return path


def _make_clip(i, clip, video, info, words, start, end, out: _Out, mode, caption_position) -> dict:
    base = f"{i:02d}"
    ass = captions.build_ass(words, start, end, out.work / f"{base}.ass", caption_position)
    tmp = render.render_clip(video, info, start, end, ass, out.work / f"{base}.mp4", mode)
    ass.unlink(missing_ok=True)
    final = _file_name(clip["title"], out.dest)
    shutil.move(str(tmp), final)  # videos go straight into the destination folder

    # Title/description/hashtags go in a .txt right next to the video, with the same name, so the scheduler
    # finds them and both files can be removed together.
    details = final.with_suffix(".txt")
    details.write_text(clip_text(clip), encoding="utf-8")
    return {**clip, "index": i, "path": str(final), "file": final.name, "details_path": str(details),
            "duration": round(end - start, 1)}


DETAILS_FOLDER = "Clip Details"  # older layout: still read by the scheduler


def clip_text(clip: dict) -> str:
    tags = " ".join(clip["hashtags"])
    return (f"TITLE:\n{clip['title']}\n\nDESCRIPTION:\n{clip['description']}\n\n{tags}\n\n"
            f"HASHTAGS:\n{tags}\n")


def _finish(title, src, out: _Out, results, progress) -> dict:
    if not results:
        raise RuntimeError("No clips could be produced.")
    summary = {"run_id": out.run_id, "source_title": title, "source": src, "folder": str(out.dest),
               "clips": results}
    (out.work / "clips.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    progress(f"Done — {len(results)} videos saved in {out.dest}")
    return summary


def load_run(run_id: str) -> dict | None:
    """Titles/hashtags for a finished job (kept out of the destination folder)."""
    p = config.RUNS_DIR / Path(run_id).name / "clips.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
