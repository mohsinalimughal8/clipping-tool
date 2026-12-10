"""Everything that differs between Windows and macOS: bundled tools, folder picker, opening folders,
the single-copy lock and caption fonts."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
# Don't flash a black console window for each ffmpeg/PowerShell call on Windows.
NO_WINDOW = {"creationflags": 0x08000000} if WINDOWS else {}


# ---------- Where personal things live (outside the tool's folder, so updates never touch them) ----------

def data_dir() -> Path:
    """Your keys, Google sign-ins, channels and settings. Kept in your user account rather than the tool's folder,
    so replacing the tool's files with a new version keeps everything set up:
      Windows: %APPDATA%\\Clipping Tool     Mac: ~/Library/Application Support/Clipping Tool"""
    override = os.getenv("CLIPPER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if WINDOWS:
        base = Path(os.getenv("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif MAC:
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Clipping Tool"


def videos_dir() -> Path:
    """Default home for finished clips and channel folders: the computer's own Videos (Movies on a Mac) folder."""
    home = Path.home()
    for name in (("Movies", "Videos") if MAC else ("Videos", "Movies")):
        if (home / name).is_dir():
            return home / name / "Clipping Tool"
    return home / "Clipping Tool"


# ---------- Bundled ffmpeg + deno (installed by pip, so nothing has to be installed by hand) ----------

def setup_tools() -> None:
    """Put the bundled ffmpeg/ffprobe (with captions + HTTPS support) and deno (which YouTube downloads need)
    first on PATH. On the very first start this downloads ffmpeg once (about 70 MB)."""
    dirs = []
    try:
        import static_ffmpeg.run as sf

        plat = Path(sf.get_platform_dir())
        if not (plat / ("ffmpeg.exe" if WINDOWS else "ffmpeg")).exists():
            print("First start: downloading the video tools (about 70 MB, one time only)…", flush=True)
        ffmpeg, _ = sf.get_or_fetch_platform_executables_else_raise()
        dirs.append(str(Path(ffmpeg).parent))
    except Exception as e:  # fall back to an ffmpeg already on this computer
        print(f"Couldn't set up the bundled ffmpeg ({e}); using the one on this computer if there is one.")
    try:
        import deno

        dirs.append(str(Path(deno.find_deno_bin()).parent))
    except Exception:
        pass
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])


def tool_status() -> dict:
    ffmpeg = shutil.which("ffmpeg")
    ok_captions = False
    if ffmpeg:
        try:
            out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True,
                                 timeout=15, **NO_WINDOW).stdout
            ok_captions = " ass " in out
        except Exception:
            pass
    return {"ffmpeg": bool(ffmpeg), "captions": ok_captions, "ffprobe": bool(shutil.which("ffprobe")),
            "deno": bool(shutil.which("deno"))}


# ---------- Folders ----------

def pick_folder(prompt: str, current: Path | None = None) -> str | None:
    """Show the system's own "choose folder" window. Returns the folder, or None if cancelled."""
    if MAC:
        prompt = prompt.replace('"', "'").replace("\\", "")
        script = ('tell application "System Events" to activate\n'
                  f'set f to choose folder with prompt "{prompt}"'
                  + (f' default location (POSIX file "{current}")' if current and current.exists() else "") +
                  '\nreturn POSIX path of f')
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    if WINDOWS:
        start = str(current) if current and current.exists() else ""
        # A hidden, top-most owner window keeps the dialog in front of the browser.
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "[System.Windows.Forms.Application]::EnableVisualStyles();"
            "$o = New-Object System.Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false;"
            " WindowState='Minimized'};"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = $env:PICK_PROMPT; $d.ShowNewFolderButton = $true;"
            "if ($env:PICK_START) { $d.SelectedPath = $env:PICK_START };"
            "if ($d.ShowDialog($o) -eq 'OK') { [Console]::OutputEncoding = [Text.Encoding]::UTF8;"
            " Write-Output $d.SelectedPath }"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "PICK_PROMPT": prompt, "PICK_START": start}, **NO_WINDOW)
        return r.stdout.strip() or None
    try:  # Linux and anything else
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title=prompt, initialdir=str(current or Path.home()))
        root.destroy()
        return chosen or None
    except Exception:
        return None


def open_folder(path) -> None:
    path = str(path)
    if WINDOWS:
        os.startfile(path)  # noqa: S606 — opens File Explorer
    elif MAC:
        subprocess.run(["open", path])
    else:
        subprocess.run(["xdg-open", path])


# ---------- Only one copy of the scheduler at a time ----------

_lock_handle = None


def single_instance_lock(path: Path) -> bool:
    """True if this process got the lock (and keeps it until it exits)."""
    global _lock_handle
    f = open(path, "a+")
    try:
        if WINDOWS:
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_handle = f
    return True


# ---------- Caption fonts ----------

def _system_font_dirs() -> list[Path]:
    if WINDOWS:
        win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"
        return [win, local]
    if MAC:
        return [Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts"),
                Path.home() / "Library/Fonts", Path("/System/Library/Fonts")]
    return [Path("/usr/share/fonts"), Path.home() / ".fonts", Path.home() / ".local/share/fonts"]


FONT_FILES = {"arial black": ["ariblk.ttf", "Arial Black.ttf"]}


def caption_fonts_dir(work_dir: Path, family: str) -> Path:
    """A folder holding the caption font, handed straight to ffmpeg so captions look the same on every computer
    (Windows builds of ffmpeg can't always find system fonts by themselves)."""
    out = work_dir / "fonts"
    out.mkdir(parents=True, exist_ok=True)
    wanted = [n.lower() for n in FONT_FILES.get(family.lower(), [])]
    if any(p.name.lower() in wanted for p in out.iterdir()):
        return out
    for d in _system_font_dirs():
        try:
            for p in d.rglob("*"):
                if p.name.lower() in wanted:
                    shutil.copy2(p, out / p.name)
                    return out
        except OSError:
            continue
    return out
