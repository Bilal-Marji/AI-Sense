"""Storage cleanup: an analysis keeps its video and frames for an hour after its last use, its results for two days."""

import json
import os
import tempfile
import time
from pathlib import Path

import pytest

from video_bridge import mcp_server, remote


def _analysis(age_s, finished=True):
    """A fake analysis folder last used `age_s` seconds ago."""
    d = Path(tempfile.mkdtemp(prefix="video_bridge_"))
    (d / "media").mkdir()
    (d / "media" / "source_1080.mp4").write_bytes(b"\0" * 1000)
    (d / "frames").mkdir()
    (d / "frames" / "overview_001.jpg").write_bytes(b"\0" * 1000)
    (d / "cue_sheet.json").write_text("{}", encoding="utf-8")
    if finished:
        (d / "run.json").write_text(json.dumps({"download": {}}), encoding="utf-8")
    then = time.time() - age_s
    for p in [*d.rglob("*"), d]:
        os.utime(p, (then, then))
    return d


def test_video_and_frames_go_after_an_hour_unused_results_stay():
    old, fresh = _analysis(mcp_server.KEEP_MEDIA_S + 60), _analysis(60)
    mcp_server._clean_old_folders()
    assert not (old / "media").exists() and not (old / "frames").exists()
    assert (old / "cue_sheet.json").exists() and (old / "run.json").exists()
    assert (old / "media_removed.txt").exists()
    assert (fresh / "media" / "source_1080.mp4").exists() and (fresh / "frames").exists()


def test_using_an_analysis_pushes_the_cleanup_back():
    d = _analysis(mcp_server.KEEP_MEDIA_S + 60)
    mcp_server._folder(str(d))  # frames()/ask_gemini() and the chat tools go through here
    mcp_server._clean_old_folders()
    assert (d / "media" / "source_1080.mp4").exists()


def test_a_running_analysis_is_left_alone():
    d = _analysis(mcp_server.KEEP_MEDIA_S + 60, finished=False)
    mcp_server._clean_old_folders()
    assert (d / "media").exists()


def test_everything_goes_after_two_days():
    d = _analysis(mcp_server.KEEP_FOLDERS_S + 60)
    mcp_server._clean_old_folders()
    assert not d.exists()


def test_looking_closer_after_cleanup_says_what_happened(monkeypatch, tmp_path):
    d = _analysis(mcp_server.KEEP_MEDIA_S + 60)
    mcp_server._clean_old_folders()
    with pytest.raises(ValueError, match="deleted after an hour"):
        mcp_server._folder(str(d), need_video=True)
    assert mcp_server._folder(str(d)) == str(d), "the results can still be read"
    monkeypatch.setattr(remote, "LAST_FOLDER", tmp_path / "last.txt")
    with pytest.raises(ValueError, match="deleted after an hour"):
        remote.read_result("frames/overview_001.jpg", folder=str(d))
    assert remote.read_result("cue_sheet.json", folder=str(d))[0].startswith("cue_sheet.json")


def test_a_cleaned_up_result_is_not_reused(monkeypatch):
    d = _analysis(mcp_server.KEEP_MEDIA_S + 60)
    assert not mcp_server._media_removed(json.dumps({"folder": str(d)}))
    mcp_server._clean_old_folders()
    assert mcp_server._media_removed(json.dumps({"folder": str(d)}))
    assert not mcp_server._media_removed(None)


def test_measure_track_from_chat_keeps_no_audio(monkeypatch):
    from video_bridge import download
    from video_bridge.local import beats

    def fake_download(link, media):
        media.mkdir(parents=True)
        (media / "audio.m4a").write_bytes(b"\0" * 1000)
        return media / "audio.m4a"

    def fake_measure(path, out):
        (out / "beats.json").write_text(json.dumps({"beats": [0.5, 1.0]}), encoding="utf-8")
        return {"bpm": 120, "big_onsets": [], "files": ["beats.json"]}

    monkeypatch.setattr(download, "download_audio", fake_download)
    monkeypatch.setattr(beats, "measure", fake_measure)
    res = json.loads(remote.measure_track("https://youtu.be/x"))
    assert res["beat_times"] == [0.5, 1.0]
    assert not (Path(res["folder"]) / "media").exists()
