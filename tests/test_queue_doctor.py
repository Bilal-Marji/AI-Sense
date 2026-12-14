import json
import os

import pytest

from conftest import live
from video_bridge import doctor, queue
from video_bridge.gemini import client as gc


@pytest.fixture
def q(tmp_path, monkeypatch):
    state, drive = tmp_path / "state", tmp_path / "G" / "My Drive"
    drive.mkdir(parents=True)
    monkeypatch.setattr(queue, "STATE_DIR", state)
    monkeypatch.setattr(queue, "RESULTS", state / "results.jsonl")
    monkeypatch.setattr(queue, "LOCK", state / "queue.lock")
    monkeypatch.setattr(queue, "drive_dirs", lambda: [drive])
    return state, drive


def _fake_analyze(tmp_path):
    def run(source, request, start, end, local=False):
        folder = tmp_path / f"run_{abs(hash(source))}"
        (folder / "frames").mkdir(parents=True)
        (folder / "cue_sheet.json").write_text("{}")
        (folder / "MANIFEST.md").write_text("# test")
        return {"status": "ok", "folder": str(folder)}
    return run


def test_queue_runs_local_and_drive_requests(q, tmp_path):
    state, drive = q
    queue.add("https://youtu.be/abc", "how is the cut done", start="1:00", end="2:00")
    # What Claude writes through the Drive connector from a phone (it may name the file a little differently).
    (drive / "video-bridge-queue (1).jsonl").write_text(
        json.dumps({"source": "https://www.tiktok.com/@x/video/1", "request": "the transition"}) + "\nnot json\n",
        encoding="utf-8")
    assert len(queue.pending()) == 2

    done = queue.process(analyze=_fake_analyze(tmp_path), log=lambda m: None)
    assert [d["status"] for d in done] == ["ok", "ok"]
    assert queue.pending() == []
    copied = list((drive / queue.DRIVE_RESULTS).glob("*/MANIFEST.md"))
    assert len(copied) == 1, "results of a phone request are copied back to Drive"

    hit = queue.find_result("https://youtu.be/abc", "60", "120")
    assert hit and hit["request"] == "how is the cut done"
    assert queue.find_result("https://youtu.be/abc") is None, "a different window is a different request"


def test_only_one_process_works_the_queue(q, tmp_path):
    queue.add("https://youtu.be/abc")
    with queue._lock() as got:
        assert got
        assert queue.process(analyze=_fake_analyze(tmp_path), log=lambda m: None) == []
    assert len(queue.process(analyze=_fake_analyze(tmp_path), log=lambda m: None)) == 1


def test_s10_doctor_without_key(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    (tmp_path / ".env.example").write_text("GEMINI_API_KEY=paste-your-key-here\n")
    monkeypatch.setattr(gc, "ENV_FILE", env)
    monkeypatch.setattr(gc, "api_key", lambda: None)
    r = doctor.run(test_call=True, install=False)
    assert r["ready"] and r["mode"].startswith("local-only")
    assert env.exists(), ".env is created so the user only pastes the key"
    steps = " ".join(r["todo"])
    assert "aistudio.google.com/apikey" in steps and ".env" in steps and "not into the chat" in steps
    assert "gemini_test_call" not in r["checks"]


@live
def test_s10_doctor_with_key():
    r = doctor.run(test_call=True)
    print(json.dumps(r["checks"].get("gemini_test_call"), indent=1))
    assert r["ready"] and r["mode"] == "full" and r["checks"]["gemini_test_call"]["ok"], r
