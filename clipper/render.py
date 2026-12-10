"""Cut, reframe to vertical 9:16, burn captions, normalise loudness and encode for YouTube Shorts."""
import subprocess
from pathlib import Path
from statistics import median

from . import config, system


def _face_track(video: Path, start: float, end: float, step: float = 0.5) -> list[tuple[float, float | None]]:
    """Sample frames and return [(t_rel, face_center_x_fraction | None)] for the most prominent face."""
    import cv2

    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(video))
    samples = []
    t = start
    while t < end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        scale = 480 / w
        small = cv2.resize(frame, (480, int(h * scale)))
        gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
        faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=6, minSize=(28, 28))
        if len(faces):
            x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            samples.append((t - start, (x + fw / 2) / 480))
        else:
            samples.append((t - start, None))
        t += step
    cap.release()
    return samples


def _crop_segments(samples, crop_frac: float, min_seg: float = 2.0) -> list[tuple[float, float]]:
    """Turn noisy face positions into a few stable crop positions with hard cuts between speakers.
    Returns [(start_t, center_x_fraction)]."""
    known = [x for _, x in samples if x is not None]
    if not known:
        return [(0.0, 0.5)]
    # forward/back fill missing detections
    filled, last = [], known[0]
    for t, x in samples:
        last = x if x is not None else last
        filled.append((t, last))

    # smooth with a rolling median (window ~2.5s)
    k = 2
    smooth = [(t, median(x for _, x in filled[max(0, i - k): i + k + 1])) for i, (t, _) in enumerate(filled)]

    segs = [[smooth[0][0], smooth[0][1], [smooth[0][1]]]]
    threshold = crop_frac * 0.35  # move only when the subject would leave the frame's centre area
    for t, x in smooth[1:]:
        cur = segs[-1]
        if abs(x - median(cur[2])) > threshold:
            segs.append([t, x, [x]])
        else:
            cur[2].append(x)
    # merge segments that are too short into the previous one
    merged = []
    for i, (t, _, xs) in enumerate(segs):
        seg_end = segs[i + 1][0] if i + 1 < len(segs) else samples[-1][0] + 0.5
        if merged and seg_end - t < min_seg:
            merged[-1][2].extend(xs)
        else:
            merged.append([t, None, xs])
    return [(t, median(xs)) for t, _, xs in merged]


def _ass_filter(ass_file: Path, cwd: Path) -> str:
    """The captions filter, pointed at our fonts folder. Paths are relative to the clip folder (ffmpeg runs there),
    so no drive letters or colons need escaping on Windows."""
    import os

    f = f"ass={ass_file.name}"
    fonts = config.CAPTION_FONTS_DIR
    if fonts and fonts.is_dir():
        try:
            rel = os.path.relpath(fonts, cwd).replace("\\", "/")
            f += f":fontsdir={rel}"
        except ValueError:  # different drive on Windows: skip, ffmpeg falls back to system fonts
            pass
    return f


def render_clip(video: Path, info: dict, start: float, end: float, ass_file: Path, out_file: Path,
                mode: str = "crop") -> Path:
    dur = end - start
    W, H = info["width"], info["height"]
    target_ratio = config.OUT_W / config.OUT_H

    if mode == "crop" and W / H > target_ratio + 0.01:
        cw = int(H * target_ratio) // 2 * 2
        crop_frac = cw / W
        segs = _crop_segments(_face_track(video, start, end), crop_frac)

        def x_for(c):
            return int(min(max(c * W - cw / 2, 0), W - cw))

        # build nested if(): x = seg0 until t1, seg1 until t2, ...
        expr = str(x_for(segs[-1][1]))
        for i in range(len(segs) - 2, -1, -1):
            expr = f"if(lt(t\\,{segs[i + 1][0]:.2f})\\,{x_for(segs[i][1])}\\,{expr})"
        vf = (f"[0:v]crop={cw}:{H}:{expr}:0,scale={config.OUT_W}:{config.OUT_H}:flags=lanczos,setsar=1,"
              f"{_ass_filter(ass_file, out_file.parent)}[v]")
    else:
        # fit: whole frame on a blurred, zoomed background
        vf = (f"[0:v]split[a][b];"
              f"[a]scale={config.OUT_W}:{config.OUT_H}:force_original_aspect_ratio=increase,"
              f"crop={config.OUT_W}:{config.OUT_H},gblur=sigma=30,eq=brightness=-0.08[bg];"
              f"[b]scale={config.OUT_W}:-2:flags=lanczos[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,{_ass_filter(ass_file, out_file.parent)}[v]")

    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{dur:.2f}",
           "-filter_complex", vf, "-map", "[v]"]
    if info["has_audio"]:
        cmd += ["-map", "0:a:0", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k",
                "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", "30", "-movflags", "+faststart", out_file.name]
    # run from the clip folder so the subtitle path needs no escaping
    subprocess.run(cmd, cwd=out_file.parent, check=True, **system.NO_WINDOW)
    return out_file
