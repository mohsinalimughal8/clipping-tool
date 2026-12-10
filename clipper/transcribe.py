"""Transcribe with faster-whisper, keeping word-level timestamps (needed for captions)."""
import json
import re
import subprocess
from pathlib import Path

from . import config, system


def _extract_audio(video: Path):
    """Decode audio to a 16 kHz mono float32 array with ffmpeg (avoids PyAV version issues)."""
    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
         "-f", "s16le", "-acodec", "pcm_s16le", "-"],
        capture_output=True, check=True, **system.NO_WINDOW,
    ).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


_model = None


def _get_model(progress=None):
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        if progress:
            progress(f"Loading speech model ({config.WHISPER_MODEL})…")
        _model = WhisperModel(config.WHISPER_MODEL, device="auto", compute_type="int8")
    return _model


def transcribe(video: Path, duration: float, progress=None) -> dict:
    """Returns {"language": str, "words": [{"w","s","e"}], "sentences": [{"id","s","e","text"}]}.
    Cached next to the video."""
    cache = video.parent / f"{video.stem}_transcript_{config.WHISPER_MODEL}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    model = _get_model(progress)
    audio = _extract_audio(video)
    segments, info = model.transcribe(audio, word_timestamps=True, vad_filter=True)

    words = []
    for seg in segments:
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append({"w": text, "s": round(float(w.start), 2), "e": round(float(w.end), 2)})
        if progress and duration:
            progress(f"Transcribing… {min(seg.end / duration, 1) * 100:.0f}%")

    result = {"language": info.language, "words": words, "sentences": _sentences(words)}
    cache.write_text(json.dumps(result), encoding="utf-8")
    return result


def _sentences(words: list[dict], max_len: float = 12.0) -> list[dict]:
    """Group words into sentence-like units (break on punctuation, long pauses, or length)."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = re.search(r"[.!?…]$", w["w"]) is not None
        pause = nxt is not None and nxt["s"] - w["e"] > 0.8
        too_long = cur[-1]["e"] - cur[0]["s"] > max_len and re.search(r"[,;:]$", w["w"])
        if nxt is None or end_punct or pause or too_long or cur[-1]["e"] - cur[0]["s"] > max_len * 1.6:
            out.append({
                "id": len(out),
                "s": cur[0]["s"],
                "e": cur[-1]["e"],
                "text": " ".join(x["w"] for x in cur),
            })
            cur = []
    return out
