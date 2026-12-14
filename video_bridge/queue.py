"""Queue for requests made while the MCP server isn't running.

Claude adds one JSON line per request to ~/.video-bridge/video-bridge-queue.jsonl. When the server starts
(or `video-bridge-queue` runs at login) the queue is worked through and each result is recorded, so a
later analyze() of the same link returns at once.
"""

import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

STATE_DIR = Path(os.environ.get("VIDEO_BRIDGE_HOME") or Path.home() / ".video-bridge")
QUEUE_FILE = STATE_DIR / "video-bridge-queue.jsonl"
RESULTS = STATE_DIR / "results.jsonl"
LOCK = STATE_DIR / "queue.lock"
# Results older than this point at analysis folders that may have been cleaned up.
RESULT_MAX_AGE_S = 2 * 24 * 3600


def add(source: str, request: str = "", start=None, end=None, local: bool = False) -> Path:
    STATE_DIR.mkdir(exist_ok=True)
    path = QUEUE_FILE
    item = {"source": source, "request": request, "start": start, "end": end, "local": local,
            "added": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return path


def pending() -> list[tuple[Path, dict]]:
    """Every queued request, oldest first. Lines that aren't valid requests are skipped."""
    if not QUEUE_FILE.is_file():
        return []
    lines = QUEUE_FILE.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    return [(QUEUE_FILE, item) for item in map(_parse, lines) if item]


def process(analyze=None, log=print) -> list[dict]:
    """Work through the queue. Only one process does this at a time (several Claude sessions may each
    start a server). Returns the results."""
    if analyze is None:
        from video_bridge.pipeline import analyze
    done = []
    with _lock() as got:
        if not got:
            return done
        for path, item in pending():
            log(f"Queue: analyzing {item['source']}")
            t = time.time()
            try:
                res = analyze(item["source"], item.get("request", ""), item.get("start"), item.get("end"),
                              local=bool(item.get("local")))
            except Exception as e:  # noqa: BLE001 - record it and move on to the next one
                res = {"status": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"}
            result = {**_key(item), "request": item.get("request", ""), "status": res["status"],
                      "folder": res.get("folder"), "message": res.get("message"), "seconds": round(time.time() - t),
                      "finished": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            STATE_DIR.mkdir(exist_ok=True)
            with RESULTS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(result, ensure_ascii=False) + "\n")
            _remove(path, item)
            done.append(result)
    return done


def find_result(source: str, start=None, end=None, local: bool = False) -> dict | None:
    """A finished queued analysis of the same request, if its folder still exists."""
    if not RESULTS.exists():
        return None
    want = _key({"source": source, "start": start, "end": end, "local": local})
    for line in reversed(RESULTS.read_text(encoding="utf-8").splitlines()):
        r = _parse(line, need=("source", "status"))
        if not r or _key(r) != want or r["status"] != "ok" or not r.get("folder"):
            continue
        age = time.time() - datetime.fromisoformat(r["finished"]).timestamp()
        if age < RESULT_MAX_AGE_S and (Path(r["folder"]) / "cue_sheet.json").exists():
            return r
    return None


def main():
    """`video-bridge-queue`: work through the queue once (e.g. from a login task)."""
    from video_bridge.mcp_server import _tools_on_path
    _tools_on_path()
    results = process()
    print(f"Processed {len(results)} queued request(s).")


def _key(item) -> dict:
    from video_bridge.probe import parse_time
    return {"source": item["source"].strip(), "start": parse_time(item.get("start")),
            "end": parse_time(item.get("end")), "local": bool(item.get("local"))}


def _parse(line: str, need=("source",)) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        item = json.loads(line)
    except json.JSONDecodeError:
        return None
    return item if isinstance(item, dict) and all(item.get(k) for k in need) else None


def _remove(path: Path, item: dict) -> None:
    """Drop one request from its queue file (rewritten so new lines added meanwhile are kept)."""
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    kept, removed = [], False
    for line in lines:
        if not removed and _parse(line) == item:
            removed = True
            continue
        kept.append(line)
    path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")


@contextmanager
def _lock():
    STATE_DIR.mkdir(exist_ok=True)
    f = open(LOCK, "a+")
    f.seek(0)
    try:
        if sys.platform == "win32":
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
        else:
            import fcntl
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
        yield True
    finally:
        f.close()


if __name__ == "__main__":
    main()
