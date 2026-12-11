import time
from pathlib import Path

import pytest

from clipper import scheduler, youtube
from conftest import make_video


def test_scheduled_upload_deletes_files(state, monkeypatch):
    ch = state(youtube={"channel_id": "UC1", "title": "T"}, privacy="public")
    v = make_video(ch["folder"], "a")
    monkeypatch.setattr(youtube, "upload", lambda *a, **k: {"video_id": "X", "privacy": "private",
                                                              "publish_at": "2030-01-01T00:00:00Z"})
    assert scheduler._upload_next(ch["id"]) is True
    after = scheduler.get(ch["id"])
    assert not v.exists() and not v.with_suffix(".txt").exists()
    assert after["history"][0]["state"] == "scheduled"
    assert after["history"][0]["video_id"] == "X"
    assert len(after["hashes"]) == 1


def test_waiting_count_includes_fresh_files(state):
    ch = state()
    make_video(ch["folder"], "new1", age=1)
    make_video(ch["folder"], "new2", age=1)
    assert scheduler.waiting_count(ch) == 2


def test_runway_days_validated(state):
    ch = state()
    assert ch["runway_days"] == 7
    with pytest.raises(ValueError):
        scheduler.update_settings(ch["id"], {"runway_days": 0})
    assert scheduler.update_settings(ch["id"], {"runway_days": 14})["runway_days"] == 14
