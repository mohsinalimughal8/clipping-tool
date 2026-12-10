import os
from pathlib import Path

from dotenv import load_dotenv

from . import system

ROOT = Path(__file__).resolve().parent.parent  # the tool's own files (replaced by updates)
DATA_DIR = system.data_dir()                     # your keys, sign-ins, channels, settings (kept by updates)
DATA_DIR.mkdir(parents=True, exist_ok=True)
try:
    DATA_DIR.chmod(0o700)  # only your user account can read it
except OSError:
    pass
PERSONAL = [".env", "client_secret.json", "youtube_cookies.txt", "channels.json", "settings.json", "tokens"]


def _move_personal_files() -> None:
    """Older versions kept personal files inside the tool's folder. Move them to DATA_DIR once, so they survive
    updates. Anything already in DATA_DIR wins; nothing is ever overwritten or deleted."""
    import json
    import shutil

    # Also the simpler GitHub version from Dec 2026, which kept its key and cookies in ~/.clipping-tool.
    sources = [(ROOT, n) for n in PERSONAL] + [(Path.home() / ".clipping-tool", n)
                                              for n in (".env", "youtube_cookies.txt")]
    for folder, name in sources:
        old, new = folder / name, DATA_DIR / name
        if not old.exists() or new.exists():
            continue
        try:
            shutil.move(str(old), str(new))
        except OSError:
            try:  # e.g. the file is in use: copy now, the old one is simply left behind
                (shutil.copytree if old.is_dir() else shutil.copy2)(old, new)
            except OSError:
                pass
    # Clips used to go to the tool's "output" folder by default. If there are clips there, keep using it so
    # nothing seems to disappear; new installs save to the Videos folder instead (see OUTPUT_DIR).
    settings = DATA_DIR / "settings.json"
    old_out = ROOT / "output"
    try:
        s = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
        if not s.get("destination") and old_out.is_dir() and any(p.name != ".DS_Store" for p in old_out.iterdir()):
            s["destination"] = str(old_out)
            settings.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass


_move_personal_files()
ENV_FILE = DATA_DIR / ".env"
load_dotenv(ENV_FILE)
load_dotenv(ROOT / ".env")  # developer override; never written by the tool
system.setup_tools()  # bundled ffmpeg + deno first on PATH (works the same on Windows and Mac)

def _ffmpeg_with_https() -> str | None:
    """yt-dlp needs an ffmpeg that can read HTTPS to download clip sections. Not every build can."""
    import shutil
    import subprocess

    dirs = os.environ.get("PATH", "").split(os.pathsep) + ["/opt/homebrew/bin", "/usr/local/bin"]
    seen = set()
    for d in dirs:
        exe = shutil.which("ffmpeg", path=d)
        if not exe or exe in seen:
            continue
        seen.add(exe)
        try:
            out = subprocess.run([exe, "-hide_banner", "-protocols"], capture_output=True, text=True,
                                 timeout=10, **system.NO_WINDOW).stdout
        except Exception:
            continue
        if any(line.strip() == "https" for line in out.splitlines()):
            return exe
    return None


FFMPEG_NET = os.getenv("FFMPEG_NET") or _ffmpeg_with_https()

# YouTube sign-in for downloads (only needed if YouTube asks to "confirm you're not a bot"):
# a browser you're signed in to YouTube with (chrome, firefox, brave, edge, safari) or a cookies.txt path.
YOUTUBE_COOKIES_BROWSER = (os.getenv("YOUTUBE_COOKIES_BROWSER") or "").strip().lower() or None
YOUTUBE_COOKIES_FILE = (os.getenv("YOUTUBE_COOKIES_FILE") or "").strip() or None
if YOUTUBE_COOKIES_FILE and not Path(YOUTUBE_COOKIES_FILE).is_absolute():
    YOUTUBE_COOKIES_FILE = str(DATA_DIR / YOUTUBE_COOKIES_FILE)

WORK_DIR = Path(os.getenv("CLIPPER_WORK_DIR", ROOT / "workspace"))
OUTPUT_DIR = Path(os.getenv("CLIPPER_OUTPUT_DIR", system.videos_dir() / "Clips"))

CAPTION_FONTS_DIR = None  # set below, once WORK_DIR exists

# Whisper model: tiny, base, small, medium, large-v3, large-v3-turbo
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")

# AI provider for picking highlights + writing titles/hashtags: gemini | openai | claude
# Leave LLM_PROVIDER empty to auto-pick based on which API key is set.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")


def llm_provider() -> str:
    p = (os.getenv("LLM_PROVIDER") or "").strip().lower()
    if p:
        if p not in ("gemini", "openai", "claude"):
            raise ValueError(f"LLM_PROVIDER must be gemini, openai or claude (got {p!r}).")
        return p
    if GEMINI_API_KEY:
        return "gemini"
    if OPENAI_API_KEY:
        return "openai"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "claude"
    raise ValueError("No AI API key found. Add GEMINI_API_KEY or OPENAI_API_KEY to the .env file.")

MIN_CLIP = float(os.getenv("MIN_CLIP_SECONDS", 40))
MAX_CLIP = float(os.getenv("MAX_CLIP_SECONDS", 60))
# Auto mode keeps every moment scoring at least this (out of 100) on the viral rubric.
MIN_VIRAL_SCORE = int(os.getenv("MIN_VIRAL_SCORE", 70))

# Output video (YouTube Shorts = vertical 1080x1920)
OUT_W, OUT_H = 1080, 1920

CAPTION_FONT = os.getenv("CAPTION_FONT", "Arial Black")
CAPTION_HIGHLIGHT = os.getenv("CAPTION_HIGHLIGHT", "#FFE600")  # current-word color

RUNS_DIR = WORK_DIR / "runs"  # internal: titles/hashtags + temp render files per job

for d in (WORK_DIR, OUTPUT_DIR, RUNS_DIR):
    d.mkdir(parents=True, exist_ok=True)
CAPTION_FONTS_DIR = system.caption_fonts_dir(WORK_DIR, CAPTION_FONT)


# ---------- Keys and options saved from the Setup page (stored in .env) ----------

def save_env(updates: dict) -> None:
    """Set (or, with None, remove) KEY=value lines in .env, keep everything else, and apply them right away."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    done = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in updates:
            done.add(key)
            if updates[key] is not None:
                out.append(f"{key}={updates[key]}")
            continue
        out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done and v is not None]
    ENV_FILE.write_text("\n".join(out).strip() + "\n", encoding="utf-8")
    try:
        ENV_FILE.chmod(0o600)
    except OSError:
        pass
    for k, v in updates.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    reload_keys()


def reload_keys() -> None:
    global GEMINI_API_KEY, OPENAI_API_KEY, YOUTUBE_COOKIES_BROWSER, YOUTUBE_COOKIES_FILE
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    YOUTUBE_COOKIES_BROWSER = (os.getenv("YOUTUBE_COOKIES_BROWSER") or "").strip().lower() or None
    YOUTUBE_COOKIES_FILE = (os.getenv("YOUTUBE_COOKIES_FILE") or "").strip() or None
    if YOUTUBE_COOKIES_FILE and not Path(YOUTUBE_COOKIES_FILE).is_absolute():
        YOUTUBE_COOKIES_FILE = str(DATA_DIR / YOUTUBE_COOKIES_FILE)

# ---------- Destination folder for finished clips (remembered between runs) ----------
SETTINGS_FILE = DATA_DIR / "settings.json"


def _settings() -> dict:
    import json

    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def get_destination() -> Path:
    return Path(_settings().get("destination") or OUTPUT_DIR).expanduser()


def set_destination(path: str) -> Path:
    import json

    p = Path(path).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    if not os.access(p, os.W_OK):
        raise PermissionError(f"Can't save files in {p}")
    s = _settings()
    s["destination"] = str(p)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    return p
