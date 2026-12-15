"""MCP tools."""

import functools
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from video_bridge import cloud

INSTRUCTIONS = (
    "Video Bridge lets you watch and hear videos. Whenever a message has a video link (YouTube, Instagram Reel, "
    "TikTok) or a video file path, call analyze() first, then read MANIFEST.md and cue_sheet.json in the folder it "
    "returns. Gemini is the source for what is seen and heard; the PC's measurements are the source for exact "
    "timing. When unsure about a moment, call frames() or ask_gemini() instead of guessing."
)

server = MCPServer("video-bridge", instructions=INSTRUCTIONS)


def explained(fn):
    """Let Claude read why a tool failed. The SDK shows only "Error executing tool <name>" for an exception that
    isn't a ToolError, which leaves Claude guessing (a cleaned-up folder, a blocked site, setup still running)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
    return wrapper

# Analysis folders are temporary; ones older than this are deleted when the server starts.
KEEP_FOLDERS_S = 2 * 24 * 3600
MAX_INLINE_SHEETS = 6
# The last analyzed folder, kept on disk so frames()/ask_gemini() still work after the server restarts.
STATE_DIR = Path(os.environ.get("VIDEO_BRIDGE_HOME") or Path.home() / ".video-bridge")
LAST_FOLDER = STATE_DIR / "last_folder.txt"
_queue_thread = None
# Running analyses. analyze() answers before the client's tool timeout and the job keeps going here; calling
# analyze() again with the same arguments picks it up instead of starting over.
_jobs = {}
_jobs_lock = threading.Lock()
KEEP_DONE_JOBS_S = 3600
# What the queue is analyzing right now (queue key -> Event set when it's done), so analyze() on the same video
# waits for that run instead of starting a second one.
_queue_running = {}
MAX_WAIT_S = 100.0


def _wait_s():
    """How long one analyze() call may wait: under the client's tool timeout (MCP_TOOL_TIMEOUT, in ms, which
    Claude Code passes on to this server), with margin. Unknown timeout: 45 s, safe under the common 60 s.
    Never more than 100 s: Claude Code moves a tool call still running after 120 s to the background."""
    if override := os.environ.get("VIDEO_BRIDGE_WAIT_S"):
        return float(override)
    try:
        limit = float(os.environ["MCP_TOOL_TIMEOUT"]) / 1000
    except (KeyError, ValueError):
        return 45.0
    return max(10.0, min(limit - 15, MAX_WAIT_S))


@server.tool()
@explained
def analyze(source: str, request: str = "", start: str | None = None, end: str | None = None,
            local: bool = False, moments: list[str] | None = None) -> str:
    """Watch and listen to a video. Use it on any video link (YouTube, Instagram Reel, TikTok) or local video
    file, without being asked, before answering anything about the video.

    source: the link or file path. request: what the user wants, in their words. start/end: a window to analyze,
    as seconds or mm:ss (e.g. start="23:38", end="28:38" for "the 5 minutes after 23:38"); leave out for the whole
    video. local: true when the user says the video is private, or must not be uploaded. moments: times the user
    pointed at ("the drop at 1:12"), for frame-by-frame close-ups.

    Takes one to several minutes. If it returns status "running", call it again with the same arguments to keep
    waiting (the work continues in between). Returns the output folder: read MANIFEST.md, then cue_sheet.json,
    then frames.
    """
    cloud.wait_ready()
    key = json.dumps([source, request, start, end, local, moments or []])
    with _jobs_lock:
        now = time.time()
        for k in [k for k, j in _jobs.items() if j["done"].is_set() and now - j["finished"] > KEEP_DONE_JOBS_S]:
            del _jobs[k]
        job = _jobs.get(key)
        if job is None or job.get("error"):
            job = {"done": threading.Event(), "started": now, "finished": 0, "result": None, "error": None}
            _jobs[key] = job
            threading.Thread(target=_run_job, args=(job, source, request, start, end, local, moments or []),
                             daemon=True, name="video-bridge-analyze").start()
    if not job["done"].wait(_wait_s()):
        return json.dumps({
            "status": "running", "elapsed_s": round(time.time() - job["started"]),
            "note": "Still watching. Call analyze again with exactly the same arguments to keep waiting; "
                    "the work continues in between and nothing is redone. Tell the user it's still going."}, indent=1)
    if job["error"]:
        raise RuntimeError(job["error"])
    return job["result"]


def _run_job(job, source, request, start, end, local, moments):
    try:
        job["result"] = _analyze_now(source, request, start, end, local, moments)
    except Exception as e:  # reported by the next analyze() call
        job["error"] = f"{type(e).__name__}: {e}"
    job["finished"] = time.time()
    job["done"].set()


def _analyze_now(source, request, start, end, local, moments):
    from video_bridge import queue
    from video_bridge.pipeline import analyze as run, with_next_step
    if (busy := _queue_running.get(_queue_key(source, start, end, local))) and not moments:
        busy.wait()
        for _ in range(20):  # the queue writes its result line just after the run ends
            if queue.find_result(source, start, end, local):
                break
            time.sleep(0.5)
    done = queue.find_result(source, start, end, local)
    if done and not moments:
        # Already analyzed from the queue while the user was away.
        res = with_next_step({"status": "ok", "folder": done["folder"], "from_queue": True,
                              "note": f"Analyzed from the queue at {done['finished']} (UTC)."}, request)
    else:
        res = run(source, request, start, end, local=local, moments=moments)
    if res["status"] == "ok":
        STATE_DIR.mkdir(exist_ok=True)
        LAST_FOLDER.write_text(res["folder"], encoding="utf-8")
        res["read_first"] = [str(Path(res["folder"]) / "MANIFEST.md"), str(Path(res["folder"]) / "cue_sheet.json")]
        sheet = json.loads((Path(res["folder"]) / "cue_sheet.json").read_text(encoding="utf-8"))
        res["gemini_summary"] = sheet["summary"]
    return json.dumps(res, indent=1, ensure_ascii=False)


@server.tool()
@explained
def frames(start: str, end: str, fps: float | None = None, folder: str | None = None) -> list:
    """Look closer at any moment of the analyzed video: every frame of start-end (or `fps` frames a second),
    as numbered, timestamped contact sheets. Times are in the original video's time (seconds or mm:ss).
    Use it whenever you're unsure what happens at a moment. folder: defaults to the last analyze()."""
    cloud.wait_ready()
    from video_bridge import closeup
    from video_bridge.probe import parse_time
    res = closeup.frames(_folder(folder), parse_time(start), parse_time(end), fps)
    out = [json.dumps(res, indent=1)]
    out += [Image(path=p) for p in res["sheets"][:MAX_INLINE_SHEETS]]
    if len(res["sheets"]) > MAX_INLINE_SHEETS:
        out.append(f"{len(res['sheets']) - MAX_INLINE_SHEETS} more sheets are listed above; read them as needed.")
    return out


@server.tool()
@explained
def measure_track(path: str) -> str:
    """Measure the user's own music (or any audio/video file): BPM, every beat, every hit (onset) with its
    strength, and loudness over time. Use it to time a build (Blender, Resolve) to the user's track."""
    cloud.wait_ready()
    from video_bridge.local.beats import measure
    out = Path(tempfile.mkdtemp(prefix="video_bridge_track_"))
    summary = measure(Path(path), out)
    summary["folder"] = str(out)
    summary["files"] = [str(out / f) for f in summary["files"]]
    summary["big_onsets"] = summary["big_onsets"][:40]
    return json.dumps(summary, indent=1)


@server.tool()
@explained
def ask_gemini(start: str, end: str, question: str, fps: float = 24, folder: str | None = None) -> str:
    """Ask Gemini a follow-up question about one window of the analyzed video (what is seen or heard there).
    Keep windows short (a few seconds) for frame-level detail. Times in the original video's time."""
    cloud.wait_ready()
    from video_bridge import closeup
    from video_bridge.probe import parse_time
    res = closeup.ask_gemini(_folder(folder), parse_time(start), parse_time(end), question, fps)
    return json.dumps(res, indent=1, ensure_ascii=False)


@server.tool()
@explained
def queue_status() -> str:
    """What's waiting in the queue (requests saved while the PC was off) and what finished recently.
    Queued videos are analyzed automatically when the PC is on; analyze() on the same link then returns
    the finished result at once."""
    from video_bridge import queue
    waiting = [{"source": i["source"], "request": i.get("request", ""), "file": str(p)} for p, i in queue.pending()]
    recent = []
    if queue.RESULTS.exists():
        for line in queue.RESULTS.read_text(encoding="utf-8").splitlines()[-10:]:
            if r := queue._parse(line, need=("source", "status")):
                recent.append(r)
    busy = _queue_thread is not None and _queue_thread.is_alive()
    return json.dumps({"processing_now": busy, "waiting": waiting, "finished_recently": recent,
                       "queue_file": str(queue.QUEUE_FILE)}, indent=1, ensure_ascii=False)


@server.tool()
@explained
def doctor(test_call: bool = True) -> str:
    """Check the setup: Python, ffmpeg, yt-dlp, the Gemini key, and a tiny test call to Gemini. Run it on first
    use and walk the user through anything listed under "todo"."""
    if not cloud.READY.is_set():
        return json.dumps({"ready": False, "setup": cloud.STATUS,
                           "note": "Still installing packages on this machine (first start); try again shortly."}, indent=1)
    from video_bridge.doctor import run
    return json.dumps(run(test_call), indent=1)


def _folder(folder):
    f = folder or (LAST_FOLDER.read_text(encoding="utf-8").strip() if LAST_FOLDER.exists() else None)
    if not f or not (Path(f) / "run.json").exists():
        raise ValueError("No analyzed video found (or its folder was cleaned up). Call analyze() first, or pass folder=.")
    return f


def _tools_on_path():
    """Tools installed after this app started (winget ffmpeg, Deno) aren't on its PATH yet; add them.
    The venv's own scripts folder too (Deno from PyPI lives there)."""
    venv_bin = str(Path(sys.executable).parent)
    if venv_bin not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = venv_bin + os.pathsep + os.environ.get("PATH", "")
    if sys.platform != "win32":
        return
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            user_path = winreg.QueryValueEx(k, "Path")[0]
    except OSError:
        user_path = ""
    extra = [os.path.expandvars(p) for p in user_path.split(";") if p]
    links = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links")
    current = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(current + [p for p in extra + [str(links)] if p not in current])


def _clean_old_folders():
    cutoff = time.time() - KEEP_FOLDERS_S
    for d in Path(tempfile.gettempdir()).glob("video_bridge_*"):
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _queue_key(source, start, end, local):
    from video_bridge import queue
    return json.dumps(queue._key({"source": source, "start": start, "end": end, "local": local}))


def _queued_analyze(source, request, start, end, local=False):
    from video_bridge.pipeline import analyze as run
    key = _queue_key(source, start, end, local)
    _queue_running.setdefault(key, threading.Event())
    try:
        return run(source, request, start, end, local=local)
    finally:
        if ev := _queue_running.pop(key, None):
            ev.set()


def _start_queue():
    """Work through requests saved while the PC was off, in the background."""
    global _queue_thread
    from video_bridge import queue
    if waiting := queue.pending():
        # Registered before the thread starts, so an analyze() of a queued video always finds it here.
        for _, item in waiting:
            _queue_running.setdefault(_queue_key(item["source"], item.get("start"), item.get("end"),
                                                 bool(item.get("local"))), threading.Event())

        def work():
            try:
                cloud.wait_ready()
                queue.process(analyze=_queued_analyze, log=lambda m: print(m, file=sys.stderr))
            finally:
                for key in list(_queue_running):  # anything not processed here (another server has the lock)
                    if ev := _queue_running.pop(key, None):
                        ev.set()
        _queue_thread = threading.Thread(target=work, daemon=True, name="video-bridge-queue")
        _queue_thread.start()


def main():
    if os.environ.get("VIDEO_BRIDGE_BOOTSTRAP") == "1":
        cloud.start_setup()
    _tools_on_path()
    _clean_old_folders()
    _start_queue()
    server.run("stdio")


if __name__ == "__main__":
    main()
