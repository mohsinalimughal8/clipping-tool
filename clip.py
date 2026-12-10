#!/usr/bin/env python3
"""Command line: python clip.py <youtube-url-or-video-file> [--clips 5] [--mode crop|fit]"""
import argparse
from pathlib import Path

from clipper import pipeline


def main():
    p = argparse.ArgumentParser(description="Turn a long video into captioned YouTube Shorts.")
    p.add_argument("source", help="YouTube (or other) URL, or path to a local video file")
    p.add_argument("--clips", type=int, default=0,
                   help="number of clips; 0 = Auto: every moment scoring at least MIN_VIRAL_SCORE (default)")
    p.add_argument("--mode", choices=["crop", "fit"], default="crop",
                   help="crop = fill the vertical frame following the speaker's face; "
                        "fit = show the full frame on a blurred background")
    p.add_argument("--captions", choices=["lower", "middle", "bottom"], default="lower",
                   help="caption position")
    p.add_argument("--out", help="folder to save the videos in (default: the last folder you chose)")
    a = p.parse_args()

    is_file = Path(a.source).expanduser().exists()
    res = pipeline.run(
        url=None if is_file else a.source,
        file=Path(a.source).expanduser() if is_file else None,
        max_clips=a.clips, mode=a.mode, caption_position=a.captions, dest=a.out,
    )
    print()
    for c in res["clips"]:
        print(f"• {c['file']}  ({c['duration']}s, score {c['score']})\n  {c['title']}\n  {' '.join(c['hashtags'])}")


if __name__ == "__main__":
    main()
