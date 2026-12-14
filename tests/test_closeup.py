import json
from pathlib import Path

import pytest

from conftest import live
from video_bridge import closeup
from video_bridge.pipeline import analyze


@pytest.fixture(scope="module")
def local_run(clip_30fps, tmp_path_factory):
    out = tmp_path_factory.mktemp("run")
    res = analyze(str(clip_30fps), "test", local=True, out_dir=out, moments=["0:04"])
    assert res["status"] == "ok" and not res["warnings"], res
    return out


def test_pick_moments_joins_overlaps(tmp_path):
    (tmp_path / "run.json").write_text(json.dumps({"source": "x", "download": {"offset": 0.0, "video_1080": "v",
                                                                               "video_720": "v"}}))
    (tmp_path / "mode.txt").write_text("full")
    (tmp_path / "gemini_pass1.json").write_text(json.dumps({"cues": [{"t": 10.3, "too_fast": True}]}))
    (tmp_path / "motion.json").write_text(json.dumps({"spikes": [{"t": 10.6, "major": True}, {"t": 40.0, "major": True},
                                                                  {"t": 50.0, "major": False}]}))
    wins = closeup.pick_moments(closeup.Folder(tmp_path), user_times=[25.0])
    assert [(a, b) for a, b, _ in wins] == [(9.8, 12.1), (24.5, 26.5), (39.5, 41.5)]
    assert "too fast" in wins[0][2] and "spike" in wins[0][2]


def test_pick_moments_no_double_cover(tmp_path):
    (tmp_path / "run.json").write_text(json.dumps({"source": "x", "download": {"offset": 0.0, "video_1080": "v",
                                                                               "video_720": "v"}}))
    (tmp_path / "mode.txt").write_text("full")
    (tmp_path / "motion.json").write_text(json.dumps({"spikes": [{"t": 64.7, "major": True}, {"t": 66.3, "major": True}]}))
    wins = closeup.pick_moments(closeup.Folder(tmp_path))
    assert [(a, b) for a, b, _ in wins] == [(64.2, 66.2), (66.2, 67.8)]


def test_user_moment_gets_every_frame(local_run):
    data = json.loads((local_run / "closeups.json").read_text())
    first = data["windows"][0]
    assert first["why"].startswith("user timestamp") and first["start"] <= 4.0 <= first["end"]
    # No frame skipped: every frame of the window at 30 fps (nearby hits may have widened it to 3 s at most).
    assert first["frames"] == pytest.approx((first["end"] - first["start"]) * 30, abs=1)
    assert first["end"] - first["start"] <= 3.0
    assert (local_run / first["tracking"]).exists()


def test_frames_any_window(local_run):
    res = closeup.frames(local_run, 7.0, 8.0)
    assert res["frames"] == 30 and res["first"] == pytest.approx(7.0, abs=0.001)
    assert all(Path(s).exists() for s in res["sheets"])
    assert closeup.frames(local_run, 0, 10, fps=2)["frames"] == 20


def test_ask_gemini_local_only(local_run):
    res = closeup.ask_gemini(local_run, 1, 2, "what sound is this?")
    assert res["mode"] == "local-only" and "Local-only mode" in res["answer"] and res["cues"] == []


@live
def test_s8_closeups_and_followups():
    """S8: frames() and ask_gemini() on one moment: every frame, and an answer about that window only."""
    runs = sorted(Path("tmp/s7").glob("**/run.json"))
    if not runs:
        pytest.skip("needs the S7 output in tmp/s7")
    folder = runs[0].parent

    close = closeup.run_closeups(folder)
    print(json.dumps(close, indent=1)[:1500])
    assert close["windows"] and close["gemini"]["windows"] == len(close["windows"])
    closeup_cues = json.loads((folder / "gemini_closeup.json").read_text(encoding="utf-8"))["cues"]
    for c in closeup_cues:
        w = close["windows"][c["window"] - 1]
        assert w["start"] - 0.3 <= c["t"] <= w["end"] + 0.3, c

    # The cut at 31.04 s (measured), at the video's 25 fps.
    look = closeup.frames(folder, 30.6, 31.6)
    assert look["frames"] == 25 and look["first"] == pytest.approx(30.6, abs=0.04)

    ans = closeup.ask_gemini(folder, 30.6, 31.6, "What changes at the cut, and what sound does it line up with?")
    print(json.dumps(ans, indent=1))
    assert ans["answer"].strip() and ans["cues"] and "note" not in ans
