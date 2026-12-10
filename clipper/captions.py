"""Build animated word-by-word captions (ASS subtitles) in the style used by popular Shorts."""
import re
from pathlib import Path

from . import config


def _ass_color(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(word: str) -> str:
    word = word.replace("{", "(").replace("}", ")").replace("\\", "")
    word = re.sub(r"[,;:]$", "", word)  # trailing commas look messy on screen
    return word.upper()


def _chunks(words: list[dict], max_words: int = 3, max_chars: int = 18) -> list[list[dict]]:
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        chars = sum(len(x["w"]) + 1 for x in cur)
        if (
            nxt is None
            or len(cur) >= max_words
            or chars + len(nxt["w"]) > max_chars
            or re.search(r"[.!?,;:…]$", w["w"])
            or nxt["s"] - w["e"] > 0.45
        ):
            out.append(cur)
            cur = []
    return out


def build_ass(words: list[dict], clip_start: float, clip_end: float, out_path: Path,
              position: str = "lower") -> Path:
    """words: transcript words (absolute times). Writes an .ass file with times relative to clip_start."""
    in_clip = [
        {"w": _clean(w["w"]), "s": w["s"] - clip_start, "e": min(w["e"], clip_end) - clip_start}
        for w in words
        if w["s"] >= clip_start - 0.05 and w["s"] < clip_end - 0.1
    ]
    in_clip = [w for w in in_clip if w["w"]]

    hi = _ass_color(config.CAPTION_HIGHLIGHT)
    margin_v = {"lower": 620, "middle": 900, "bottom": 420}.get(position, 620)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.OUT_W}
PlayResY: {config.OUT_H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{config.CAPTION_FONT},88,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,7,4,2,70,70,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    chunks = _chunks(in_clip)
    for ci, chunk in enumerate(chunks):
        chunk_end = chunk[-1]["e"]
        if ci + 1 < len(chunks) and chunks[ci + 1][0]["s"] - chunk_end < 0.6:
            chunk_end = chunks[ci + 1][0]["s"]  # avoid flicker between close chunks
        for wi, w in enumerate(chunk):
            start = chunk[0]["s"] if wi == 0 else w["s"]
            end = chunk[wi + 1]["s"] if wi + 1 < len(chunk) else chunk_end
            if end <= start:
                continue
            parts = []
            for j, x in enumerate(chunk):
                if j == wi:
                    parts.append(f"{{\\c{hi}\\fscx110\\fscy110}}{x['w']}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
                else:
                    parts.append(x["w"])
            # first word of a chunk gets a small pop-in animation
            pop = "{\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)}" if wi == 0 else ""
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{pop}{' '.join(parts)}")

    out_path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return out_path
