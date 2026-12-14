"""S9: the MCP server over real stdio, as Claude Code starts it."""

import json
import sys

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

TOOLS = {"analyze", "frames", "measure_track", "ask_gemini", "doctor", "queue_status"}


def _text(result):
    return next(c.text for c in result.content if getattr(c, "type", "") == "text")


def test_s9_tools_list_and_run(clip_30fps, tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["-m", "video_bridge.mcp_server"],
                                   env={"VIDEO_BRIDGE_HOME": str(tmp_path)})

    async def main():
        async with Client(params, read_timeout_seconds=600) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == TOOLS
            assert "video link" in tools["analyze"].description

            doc = json.loads(_text(await client.call_tool("doctor", {"test_call": False})))
            assert doc["ready"]

            res = json.loads(_text(await client.call_tool(
                "analyze", {"source": str(clip_30fps), "request": "test", "local": True})))
            assert res["status"] == "ok" and res["mode"] == "local-only"

            look = await client.call_tool("frames", {"start": "0:02", "end": "0:03"})
            info = json.loads(_text(look))
            assert info["frames"] == 30
            assert sum(1 for c in look.content if getattr(c, "type", "") == "image") == len(info["sheets"])

            track = json.loads(_text(await client.call_tool("measure_track", {"path": str(clip_30fps)})))
            assert track["duration_s"] == pytest.approx(10, abs=0.1)

            ans = json.loads(_text(await client.call_tool(
                "ask_gemini", {"start": "1", "end": "2", "question": "what plays here?"})))
            assert "Local-only mode" in ans["answer"]

    anyio.run(main)


def test_e3_queue_runs_when_the_server_starts(clip_30fps, tmp_path):
    """A request saved while the PC was off is analyzed when the server starts, and analyze() then reuses it."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "video-bridge-queue.jsonl").write_text(
        json.dumps({"source": str(clip_30fps), "request": "queued test", "local": True}) + "\n", encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=["-m", "video_bridge.mcp_server"],
                                   env={"VIDEO_BRIDGE_HOME": str(home)})

    async def main():
        async with Client(params, read_timeout_seconds=600) as client:
            for _ in range(240):
                status = json.loads(_text(await client.call_tool("queue_status", {})))
                if not status["processing_now"] and status["finished_recently"]:
                    break
                await anyio.sleep(1)
            assert status["waiting"] == [] and status["finished_recently"][0]["status"] == "ok", status
            res = json.loads(_text(await client.call_tool("analyze", {"source": str(clip_30fps), "local": True})))
            assert res["status"] == "ok" and res.get("from_queue"), res

    anyio.run(main)
