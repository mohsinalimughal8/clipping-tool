import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

# Each person's own settings (AI key, YouTube cookies, save folder) live outside the tool's folder,
# so replacing the folder with a newer version keeps them.
APP_HOME = Path(os.getenv("CLIPPING_TOOL_HOME", Path.home() / ".clipping-tool")).expanduser()
APP_HOME.mkdir(parents=True, exist_ok=True)
ENV_FILE = APP_HOME / ".env"
COOKIES_PATH = APP_HOME / "youtube_cookies.txt"
load_dotenv(ENV_FILE)
load_dotenv(ROOT / ".env")  # older installs kept settings in the tool's folder

_FFMPEG_DIRS = ["/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"]


def _find_ffmpeg(flag: str, wanted: str) -> str | None:
    """First ffmpeg whose `ffmpeg <flag>` output lists `wanted` (a protocol or filter name)."""
    import shutil
    import subprocess

    dirs = _FFMPEG_DIRS + os.environ.get("PATH", "").split(os.pathsep) + ["/opt/homebrew/bin", "/usr/local/bin"]
    seen = set()
    for d in dirs:
        exe = shutil.which("ffmpeg", path=d)
        if not exe or exe in seen:
            continue
        seen.add(exe)
        try:
            out = subprocess.run([exe, "-hide_banner", flag], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            continue
        if any(wanted in line.split()[:2] for line in out.splitlines() if line.strip()):
            return exe
    return None


# yt-dlp needs an ffmpeg that can read HTTPS to download clip sections; rendering captions needs
# one with libass (the "subtitles" filter). Homebrew's ffmpeg-full has both.
FFMPEG_NET = os.getenv("FFMPEG_NET") or _find_ffmpeg("-protocols", "https")
FFMPEG = os.getenv("FFMPEG") or _find_ffmpeg("-filters", "subtitles") or "ffmpeg"
_probe = Path(FFMPEG).with_name("ffprobe")
FFPROBE = str(_probe) if _probe.exists() else "ffprobe"

# YouTube sign-in for downloads (only needed if YouTube asks to "confirm you're not a bot"):
# a browser you're signed in to YouTube with (chrome, firefox, brave, edge, safari) or a cookies.txt path.
YOUTUBE_COOKIES_BROWSER = (os.getenv("YOUTUBE_COOKIES_BROWSER") or "").strip().lower() or None
YOUTUBE_COOKIES_FILE = (os.getenv("YOUTUBE_COOKIES_FILE") or "").strip() or None
if YOUTUBE_COOKIES_FILE and not Path(YOUTUBE_COOKIES_FILE).is_absolute():
    YOUTUBE_COOKIES_FILE = str(ROOT / YOUTUBE_COOKIES_FILE)
if (not YOUTUBE_COOKIES_FILE or not Path(YOUTUBE_COOKIES_FILE).exists()) and COOKIES_PATH.exists():
    YOUTUBE_COOKIES_FILE = str(COOKIES_PATH)  # added on the app's setup page

WORK_DIR = Path(os.getenv("CLIPPER_WORK_DIR", ROOT / "workspace"))
OUTPUT_DIR = Path(os.getenv("CLIPPER_OUTPUT_DIR", Path.home() / "Movies" / "Clipping Tool"))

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

# ---------- Destination folder for finished clips (remembered between runs) ----------
SETTINGS_FILE = APP_HOME / "settings.json"


def _settings() -> dict:
    import json

    for f in (SETTINGS_FILE, ROOT / "settings.json"):
        try:
            return json.loads(f.read_text())
        except (OSError, ValueError):
            continue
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
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    return p


# ---------- First-run setup (AI key + YouTube cookies), saved in APP_HOME ----------

def setup_status() -> dict:
    try:
        provider = llm_provider()
    except ValueError:
        provider = None
    cookies = YOUTUBE_COOKIES_FILE if YOUTUBE_COOKIES_FILE and Path(YOUTUBE_COOKIES_FILE).exists() else None
    return {"ai_provider": provider, "has_cookies": bool(cookies or YOUTUBE_COOKIES_BROWSER),
            "captions_ok": FFMPEG != "ffmpeg",
            "downloads_ok": FFMPEG_NET is not None}


def _write_env(key: str, value: str) -> None:
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    lines = [ln for ln in lines if not ln.strip().startswith(f"{key}=")] + [f"{key}={value}"]
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)
    os.environ[key] = value


def save_gemini_key(api_key: str) -> None:
    global GEMINI_API_KEY
    _write_env("GEMINI_API_KEY", api_key)
    GEMINI_API_KEY = api_key


def save_cookies(data: bytes) -> None:
    global YOUTUBE_COOKIES_FILE
    COOKIES_PATH.write_bytes(data)
    COOKIES_PATH.chmod(0o600)
    YOUTUBE_COOKIES_FILE = str(COOKIES_PATH)
