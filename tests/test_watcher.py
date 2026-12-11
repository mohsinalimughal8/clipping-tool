import re
import time

import pytest

from clipper import scheduler, watcher
from conftest import make_video

DAY = 86400


def vids(*ids):
    return [{"id": i, "title": f"Video {i}", "url": f"https://www.youtube.com/watch?v={i}"} for i in ids]


@pytest.fixture
def w(tmp_path, monkeypatch, state):
    """Empty watch list in tmp_path, a receiving channel, and a controllable channel listing."""
    monkeypatch.setattr(watcher, "WATCH_FILE", tmp_path / "watch.json")
    listing = {"videos": vids("v3", "v2", "v1")}
    def fake_resolve(url):
        h = re.search(r"@(\w+)", url).group(1)
        return {"channel_id": "UCsrc" + h, "name": "Source " + h,
                "videos_url": f"https://www.youtube.com/channel/UCsrc{h}/videos"}
    monkeypatch.setattr(watcher, "resolve", fake_resolve)

    def fake_list(url):
        v = listing["videos"]
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(watcher, "list_videos", fake_list)
    ch = state("Mine")
    return {"ch": ch, "listing": listing}


def pending():
    return watcher._load()["pending"]


def test_add_marks_existing_seen(w):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    watcher.check()
    assert pending() == []


def test_new_video_found(w):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    w["listing"]["videos"] = vids("v4", "v3", "v2", "v1")
    watcher.check()
    p = pending()
    assert [e["video_id"] for e in p] == ["v4"]
    assert p[0]["target"] == w["ch"]["id"]


def test_failed_listing_changes_nothing(w):
    s = watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    seen = watcher._load()["sources"][0]["seen"]
    w["listing"]["videos"] = RuntimeError("no internet")
    watcher.check()
    src = watcher._load()["sources"][0]
    assert pending() == [] and src["seen"] == seen
    assert "no internet" in src["last_error"]


def test_disabled_source_not_checked(w):
    s = watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    watcher.update_source(s["id"], {"enabled": False})
    w["listing"]["videos"] = vids("v4", "v3")
    watcher.check()
    assert pending() == []


def test_old_pending_dropped(w):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    w["listing"]["videos"] = vids("v4", "v3")
    watcher.check(now=time.time() - 8 * DAY)
    assert len(pending()) == 1
    watcher.check()
    assert pending() == []


def test_dedupe_two_sources(w):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    watcher.add_source("https://www.youtube.com/@b", w["ch"]["id"])
    w["listing"]["videos"] = vids("v4", "v3", "v2", "v1")
    watcher.check()
    assert [e["video_id"] for e in pending()] == ["v4"]


def test_add_rejects_unknown_target(w):
    with pytest.raises(ValueError):
        watcher.add_source("https://www.youtube.com/@a", "nope")


def test_add_rejects_same_source_twice(w):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    with pytest.raises(ValueError):
        watcher.add_source("https://www.youtube.com/@a/videos", w["ch"]["id"])


def test_remove_source_drops_its_pending(w):
    s = watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    w["listing"]["videos"] = vids("v4", "v3")
    watcher.check()
    watcher.remove_source(s["id"])
    assert pending() == [] and watcher._load()["sources"] == []


def test_runway(w, state):
    now = time.time()
    ch = scheduler.update(w["ch"]["id"], lambda c: c.update(daily_limit=4, history=[
        {"state": "scheduled", "video_id": "y", "publish_at": now + 3 * DAY, "posted_at": now}]))
    for i in range(8):
        make_video(ch["folder"], f"c{i}")
    assert watcher.runway(scheduler.get(ch["id"]), now) == pytest.approx(5 * DAY)
    scheduler.update(ch["id"], lambda c: c.update(channel_limit={"count": 2, "at": now}))
    assert watcher.runway(scheduler.get(ch["id"]), now) == pytest.approx(7 * DAY)


def test_runway_empty_channel_is_zero(w):
    assert watcher.runway(scheduler.get(w["ch"]["id"]), time.time()) == 0


def _found(w, *ids, at=None):
    watcher.add_source("https://www.youtube.com/@a", w["ch"]["id"])
    w["listing"]["videos"] = vids(*ids, "v3", "v2", "v1")
    watcher.check(now=at)


def test_pick_newest_when_short(w):
    _found(w, "v5", "v4")
    p = watcher.pick(time.time(), set())
    assert p["video_id"] == "v5"


def test_pick_newest_check_first(w):
    _found(w, "v4", at=time.time() - DAY)
    w["listing"]["videos"] = vids("v5", "v4", "v3")
    watcher.check()
    assert watcher.pick(time.time(), set())["video_id"] == "v5"


def test_pick_none_when_covered(w):
    _found(w, "v4")
    now = time.time()
    scheduler.update(w["ch"]["id"], lambda c: c.update(history=[
        {"state": "scheduled", "video_id": "y", "publish_at": now + 8 * DAY, "posted_at": now}]))
    assert watcher.pick(now, set()) is None


def test_pick_skips_busy_target(w):
    _found(w, "v4")
    assert watcher.pick(time.time(), {w["ch"]["id"]}) is None


def test_pick_skips_missing_channel_or_folder(w):
    _found(w, "v4")
    import shutil
    shutil.rmtree(w["ch"]["folder"])
    assert watcher.pick(time.time(), set()) is None
    scheduler.remove_channel(w["ch"]["id"])
    assert watcher.pick(time.time(), set()) is None


def test_finished_ok_removes_pending(w):
    _found(w, "v4")
    watcher.finished("v4", w["ch"]["id"], True, None)
    assert pending() == []
    assert watcher._load()["sources"][0]["last_clipped"] == "Video v4"


def test_finished_failure_drops_after_three(w):
    _found(w, "v4")
    for i in range(2):
        watcher.finished("v4", w["ch"]["id"], False, "boom")
        assert pending()[0]["tries"] == i + 1
    watcher.finished("v4", w["ch"]["id"], False, "boom")
    assert pending() == []
    assert "boom" in watcher._load()["sources"][0]["last_error"]


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/@x", "www.youtube.com/@x/videos", "https://youtube.com/@x/shorts",
    "https://www.youtube.com/channel/UCabc", "https://www.youtube.com/watch?v=abc", "https://youtu.be/abc",
    "@x"])
def test_resolve_variants(url, monkeypatch):
    seen = []

    def fake_info(u, flat):
        seen.append(u)
        return {"channel_id": "UCabc", "channel": "X", "id": "UCabc"}
    monkeypatch.setattr(watcher, "_info", fake_info)
    r = watcher.resolve(url)
    assert r == {"channel_id": "UCabc", "name": "X",
                 "videos_url": "https://www.youtube.com/channel/UCabc/videos"}
    assert not seen[0].endswith(("/videos", "/shorts"))


@pytest.mark.parametrize("url", ["https://example.com/x", "", "hello world"])
def test_resolve_rejects_other_links(url):
    with pytest.raises(ValueError):
        watcher.resolve(url)


class FakeJobs:
    def __init__(self):
        self.calls, self.states = [], {}

    def submit(self, url, dest, title):
        job = f"j{len(self.calls)}"
        self.calls.append((url, dest, title))
        self.states[job] = ("running", None)
        return job

    def status(self, job):
        return self.states.get(job, ("missing", None))


@pytest.fixture
def loop(monkeypatch):
    monkeypatch.setattr(watcher, "_active", {})
    monkeypatch.setattr(watcher, "_checked", False)
    return FakeJobs()


def test_step_submits_newest_then_next(w, loop):
    _found(w, "v5", "v4")
    now = time.time()
    watcher._step(now, loop.submit, loop.status)
    assert loop.calls == [("https://www.youtube.com/watch?v=v5", w["ch"]["folder"], "Video v5")]
    watcher._step(now, loop.submit, loop.status)  # still running: nothing new for this channel
    assert len(loop.calls) == 1
    loop.states["j0"] = ("done", None)
    watcher._step(now, loop.submit, loop.status)
    assert [p["video_id"] for p in pending()] == ["v4"]
    assert loop.calls[-1][0].endswith("v4")


def test_step_checks_on_first_run_and_daily(w, loop, monkeypatch):
    calls = []
    def fake_check(now=None):
        calls.append(now)
        s = watcher._load(); s["last_check"] = now; watcher._save(s)
    monkeypatch.setattr(watcher, "check", fake_check)
    now = time.time()
    watcher._step(now, loop.submit, loop.status)
    watcher._step(now + 60, loop.submit, loop.status)
    assert len(calls) == 1
    s = watcher._load(); s["last_check"] = now - watcher.DAY; watcher._save(s)
    watcher._step(now + 120, loop.submit, loop.status)
    assert len(calls) == 2


def test_step_failed_job_counts_a_try(w, loop):
    _found(w, "v4")
    now = time.time()
    watcher._step(now, loop.submit, loop.status)
    loop.states["j0"] = ("error", "No clips could be produced.")
    watcher._step(now, loop.submit, loop.status)
    assert pending()[0]["tries"] == 1
    assert len(loop.calls) == 1  # not again straight away (e.g. the AI key's limit was reached)
    watcher._step(now + 3600, loop.submit, loop.status)
    assert len(loop.calls) == 2  # an hour later it's tried again


def test_step_restarted_job_is_not_a_try(w, loop):
    _found(w, "v4")
    now = time.time()
    watcher._step(now, loop.submit, loop.status)
    loop.states.clear()  # the app restarted: the job is gone
    watcher._step(now, loop.submit, loop.status)
    assert pending()[0]["tries"] == 0


def test_step_waits_without_ai_key(w, loop):
    _found(w, "v4")
    watcher._step(time.time(), loop.submit, loop.status, ready=lambda: False)
    assert loop.calls == [] and pending()[0]["tries"] == 0


def test_pick_skips_videos_from_a_source_turned_off(w):
    _found(w, "v4")
    sid = watcher._load()["sources"][0]["id"]
    watcher.update_source(sid, {"enabled": False})
    assert watcher.pick(time.time(), set()) is None
    watcher.update_source(sid, {"enabled": True})
    assert watcher.pick(time.time(), set())["video_id"] == "v4"
