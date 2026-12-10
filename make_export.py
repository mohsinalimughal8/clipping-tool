#!/usr/bin/env python3
"""Build dist/Clipping Tool.zip — a clean copy anyone can run on Windows or Mac.

Only the files listed below are included (an allowlist), so private things — your .env keys, client_secret.json,
tokens/, youtube_cookies.txt, channels.json, settings.json — and big folders (.venv, workspace, output, Channels)
can never end up in the zip. Run:  .venv/bin/python make_export.py
"""
import re
import shutil
import stat
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "Clipping Tool"
INCLUDE = [
    "START HERE.html", "Start Clipping Tool.command", "Start Clipping Tool.bat",
    "README.md", "requirements.txt", ".env.example", "app.py", "clip.py",
    "clipper/*.py", "templates/*.html", "static/*", "static/fonts/*",
]
EXECUTABLE = {"Start Clipping Tool.command"}
PRIVATE = {".env", "client_secret.json", "youtube_cookies.txt", "channels.json", "settings.json"}


def main() -> None:
    dist = ROOT / "dist"
    out = dist / NAME
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    files = []
    for pattern in INCLUDE:
        matches = sorted(p for p in ROOT.glob(pattern) if p.is_file())
        if not matches:
            raise SystemExit(f"Missing: {pattern}")
        files += matches
    for src in files:
        rel = src.relative_to(ROOT)
        assert rel.name not in PRIVATE and "tokens" not in rel.parts, rel
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    version = re.search(r'__version__ = "([^"]+)"', (ROOT / "clipper" / "__init__.py").read_text()).group(1)
    for old in dist.glob(f"{NAME}*.zip"):
        old.unlink()
    zpath = dist / f"{NAME} {version}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(out.rglob("*")):
            if f.is_dir():
                continue
            rel = f.relative_to(dist).as_posix()
            info = zipfile.ZipInfo.from_file(f, rel)
            mode = 0o755 if f.name in EXECUTABLE else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16  # keeps the Mac start file double-clickable
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f.read_bytes())
    print(f"{zpath}  ({zpath.stat().st_size / 1024:.0f} KB, {len(files)} files)")


if __name__ == "__main__":
    main()
