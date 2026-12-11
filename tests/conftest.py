import os
import sys
import tempfile
from pathlib import Path

# Personal data goes to a throwaway folder, never the real one. Must be set before any clipper import.
os.environ["CLIPPER_DATA_DIR"] = tempfile.mkdtemp(prefix="clipper-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from clipper import scheduler  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    """Empty scheduler state in tmp_path; returns a helper that adds a channel with its own folder."""
    monkeypatch.setattr(scheduler, "STATE_FILE", tmp_path / "channels.json")

    def add(name="Test", **settings):
        ch = scheduler.add_channel(name, str(tmp_path / name))
        if settings:
            ch = scheduler.update(ch["id"], lambda c: c.update(settings))
        return ch
    return add


def make_video(folder: Path, name: str, age: float = 600, size: int = 1000) -> Path:
    """A fake clip (and its .txt) last changed `age` seconds ago."""
    v = Path(folder) / f"{name}.mp4"
    v.write_bytes(os.urandom(size))
    v.with_suffix(".txt").write_text(f"TITLE:\n{name}\n\nHASHTAGS:\n#a #b\n", encoding="utf-8")
    import time
    t = time.time() - age
    for p in (v, v.with_suffix(".txt")):
        os.utime(p, (t, t))
    return v
