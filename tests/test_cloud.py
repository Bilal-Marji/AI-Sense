"""Cloud sessions: Gemini-only results when the download is blocked, and the .mcp.json launcher."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from video_bridge import closeup, pipeline
from video_bridge.download import NeedLocalFile
from video_bridge.probe import ProbeInfo

URL = "https://www.youtube.com/watch?v=test"
REPO = Path(__file__).resolve().parents[1]


def _cue(t, kind, what):
    return {"t": t, "t_end": t + 1, "kind": kind, "what": what, "visual_link": "", "sound_link": "",
            "too_fast": False, "confidence": "high", "evidence": "seen"}


@pytest.fixture
def blocked_youtube(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "probe", lambda s: ProbeInfo(URL, False, "Test", 60.0, "youtube"))
    monkeypatch.setattr(pipeline.modes, "choose", lambda local: ("full", "test"))

    def blocked(*a, **k):
        raise NeedLocalFile("Sign in to confirm you're not a bot")

    def fake_pass(name, cues):
        def run(url, out, start, end):
            (out / f"gemini_{name}.json").write_text(json.dumps({"summary": name, "cues": cues}))
            return {"cues": len(cues)}
        return run

    monkeypatch.setattr(pipeline, "download", blocked)
    monkeypatch.setattr(pipeline, "_pass1_youtube", fake_pass("pass1", [_cue(3, "transition", "Whip pan")]))
    monkeypatch.setattr(pipeline, "_audio_youtube", fake_pass("audio", [_cue(3.2, "audio", "Whoosh")]))
    return tmp_path


def test_blocked_download_keeps_gemini_half(blocked_youtube):
    res = pipeline.analyze(URL, "how is the transition done", out_dir=blocked_youtube)
    assert res["status"] == "ok" and res["partial"] == "gemini_only", res
    assert "no exact beat/cut times" in res["note"]
    sheet = json.loads((blocked_youtube / "cue_sheet.json").read_text())
    assert sheet["labels"]["perceived"] == 2 and sheet["bpm"] is None
    assert "Gemini-only" in (blocked_youtube / "MANIFEST.md").read_text(encoding="utf-8")

    with pytest.raises(closeup.NoVideo):
        closeup.frames(blocked_youtube, 2, 4)


def test_followup_reads_the_youtube_link(blocked_youtube, monkeypatch):
    pipeline.analyze(URL, "x", out_dir=blocked_youtube)
    seen = {}

    class FakeGemini:
        def ask(self, video, start, end, question, offset, fps):
            seen["video"] = video
            return {"answer": "a whip pan", "cues": [_cue(3, "motion", "pan")], "meta": {"model": "m"}}

    monkeypatch.setattr("video_bridge.gemini.client.Gemini", FakeGemini)
    res = closeup.ask_gemini(blocked_youtube, 2.5, 4, "what is the move?")
    assert seen["video"] == URL and res["answer"] == "a whip pan"


def test_blocked_non_youtube_still_asks_for_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "probe", lambda s: ProbeInfo("https://www.instagram.com/reel/x", False, "R", 20.0, "instagram"))
    monkeypatch.setattr(pipeline.modes, "choose", lambda local: ("full", "test"))
    monkeypatch.setattr(pipeline, "download", lambda *a, **k: (_ for _ in ()).throw(NeedLocalFile("blocked")))
    assert pipeline.analyze("https://www.instagram.com/reel/x", out_dir=tmp_path)["status"] == "need_file"


def _list_tools(command, args, cwd, timeout=600):
    params = StdioServerParameters(command=command, args=args, cwd=str(cwd))

    async def main():
        async with Client(params, read_timeout_seconds=timeout) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            doc = json.loads(next(c.text for c in (await client.call_tool("doctor", {"test_call": False})).content
                                  if getattr(c, "type", "") == "text"))
            return tools, doc

    return anyio.run(main)


def test_mcp_json_launcher_uses_the_repo_venv():
    """What Claude Code runs from .mcp.json in this repo: system python -> scripts/run_mcp.py -> .venv."""
    cfg = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["video-bridge"]
    python = shutil.which(cfg["command"]) or sys.executable
    tools, doc = _list_tools(python, cfg["args"], REPO)
    assert "analyze" in tools and doc["ready"], doc
