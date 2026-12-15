import json
import time

import pytest

from conftest import live
from video_bridge.merge import merge
from video_bridge.pipeline import MAKE_NOTE, analyze, with_next_step


@pytest.mark.parametrize("request_text, asks_first", [
    ("at 23:38, the next 5 minutes, make that for me.", True),
    ("recreate this transition in Blender", True),
    ("time my edit to this", True),
    ("can you build this in After Effects?", True),
    ("how did they sync the transitions to the beat here?", False),
    ("what song is this", False),
    ("", False),
])
def test_make_requests_get_a_next_step_to_ask_first(request_text, asks_first):
    """E2 on the PC: asked to 'make that for me', Claude built a script at once with placeholders."""
    res = with_next_step({"status": "ok"}, request_text)
    assert (res.get("next_step") == MAKE_NOTE) == asks_first


def _cue(t, kind, what="x"):
    return {"t": t, "t_end": t + 0.5, "kind": kind, "what": what, "visual_link": "", "sound_link": "",
            "too_fast": False, "confidence": "high", "evidence": "e"}


def _write(d, name, data):
    (d / name).write_text(json.dumps(data))


def test_failed_step_keeps_every_model_attempt():
    """The Reel run's manifest showed 'gemini-3.5-flash-li' and stopped: the 300-character cap cut the last attempt."""
    from concurrent.futures import Future

    from video_bridge.gemini.client import AllModelsBusy
    from video_bridge.pipeline import _collect

    attempts = ["gemini-4-hydrogen: 429 RESOURCE_EXHAUSTED after 0 s (daily quota used up)",
                "gemini-3.8-flash: 503 UNAVAILABLE after 1 s", "gemini-3.8-flash: 504 DEADLINE_EXCEEDED after 119 s",
                "gemini-3.5-flash-lite: 503 UNAVAILABLE after 4 s", "gemini-3.5-flash-lite: 503 UNAVAILABLE after 61 s",
                "gemini-3.5-flash-lite: 504 DEADLINE_EXCEEDED after 180 s"]
    future = Future()
    future.set_exception(AllModelsBusy("Gemini is busy or out of free quota on every model:\n  " + "\n  ".join(attempts)))
    run = {"steps": {}, "warnings": []}
    assert _collect("gemini_pass1", future, run) is False
    assert run["warnings"][0].endswith(attempts[-1])


def test_merge_labels_and_snapping(tmp_path):
    _write(tmp_path, "gemini_pass1.json", {"summary": "s", "cues": [
        _cue(26.0, "transition", "hard cut to burrow"),   # measured cut at 27.4 -> snaps (1.4 s)
        _cue(50.0, "visual", "sunrise"),                  # nothing measured near -> perceived only
    ]})
    _write(tmp_path, "gemini_audio.json", {"summary": "a", "cues": [_cue(10.1, "audio", "snare hit")]})
    _write(tmp_path, "beats.json", {"bpm": 120, "alt_bpm": 60, "onsets": [
        {"t": 9.95, "strength": 0.3}, {"t": 10.2, "strength": 0.9}, {"t": 33.0, "strength": 0.8}]})
    _write(tmp_path, "scenes.json", [{"start": 0.0}, {"start": 27.433}])
    _write(tmp_path, "motion.json", {"cuts": [27.433], "spikes": []})

    sheet = merge(tmp_path)
    by_what = {x["what"]: x for x in sheet["lines"]}
    cut = by_what["hard cut to burrow"]
    assert cut["label"] == "perceived + measured" and cut["t"] == 27.433 and cut["t_gemini"] == 26.0
    snare = by_what["snare hit"]
    assert snare["t"] == 10.2, "should snap to the strongest onset nearby, not the closest"
    assert by_what["sunrise"]["label"] == "perceived"
    # The big hit at 33 s that Gemini never mentioned is listed as measured; the used cut isn't repeated.
    measured = [x for x in sheet["lines"] if x["label"] == "measured"]
    assert [x["t"] for x in measured] == [33.0]
    assert sheet["labels"] == {"perceived": 1, "measured": 1, "perceived + measured": 2}


def test_local_only_run(clip_30fps, tmp_path):
    res = analyze(str(clip_30fps), "test", local=True, out_dir=tmp_path)
    assert res["status"] == "ok" and res["mode"] == "local-only" and not res["warnings"]
    for name in ("cue_sheet.json", "beats.json", "loudness.json", "scenes.json", "motion.json", "MANIFEST.md"):
        assert (tmp_path / name).exists(), name
    assert not (tmp_path / "gemini_pass1.json").exists()
    assert (tmp_path / "mode.txt").read_text() == "local-only"
    assert "Local-only mode" in (tmp_path / "MANIFEST.md").read_text()


@live
def test_s7_parallel_run(tmp_path):
    """S7: full run on a 1-minute clip. Both sides finish, total is near the slower side, all three labels."""
    t = time.time()
    res = analyze("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "how is the edit synced to the music?",
                  start="0:30", end="1:30", out_dir=tmp_path)
    total = time.time() - t
    s = res["seconds"]
    print(json.dumps(res, indent=1))
    assert res["status"] == "ok" and res["mode"] == "full" and not res["warnings"]
    assert all(v > 0 for v in res["labels"].values()), res["labels"]
    pc_side = s["download"] + max(s["beats"], s["scenes"], s["motion"], s["frames"])
    gemini_side = max(s["gemini_pass1"], s["gemini_audio"])  # both start at once from the YouTube link
    one_by_one = s["download"] + sum(s[k] for k in ("beats", "scenes", "motion", "frames", "gemini_pass1", "gemini_audio"))
    print(f"total {total:.0f}s; PC side {pc_side:.0f}s, Gemini side {gemini_side:.0f}s, one by one {one_by_one:.0f}s")
    assert total <= max(pc_side, gemini_side) + 20  # close to the slower side
    assert total < 0.7 * one_by_one  # not the sum


def test_video_without_sound_says_so(clip_30fps, tmp_path):
    import subprocess
    silent = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(clip_30fps), "-an", "-c:v", "copy", str(silent)], check=True)
    res = analyze(str(silent), "test", local=True, out_dir=tmp_path / "out")
    assert res["status"] == "ok" and res["no_sound"]
    assert any(w.startswith("No sound:") for w in res["warnings"])
    assert not any("failed" in w for w in res["warnings"]), res["warnings"]
    assert (tmp_path / "out" / "scenes.json").exists() and not (tmp_path / "out" / "beats.json").exists()
