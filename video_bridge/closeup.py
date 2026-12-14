"""Close-up pass, frames() and ask_gemini().

All three work on an analysis folder made by pipeline.analyze(). Times in and out are in the
original video's time; run.json holds the offset of the downloaded clip.
"""

import json
from pathlib import Path

from video_bridge import merge, modes
from video_bridge.local.frames import contact_sheets, dense_window
from video_bridge.local.motion import track

WINDOW_BEFORE_S = 0.5
WINDOW_AFTER_S = 1.5
MAX_WINDOW_S = 3.0
MAX_WINDOWS = 8
MAX_SPOKEN_STEPS = 4
CLOSEUP_FPS = 24
# Gemini answers this far outside a window are treated as being about something else.
WINDOW_SLACK_S = 0.25

LOCAL_ONLY_REPLY = ("Local-only mode: nothing is sent to Gemini, so there is no answer about how this sounds or looks. "
                    "Use frames() and the measured files (beats, motion, transcript) instead, and don't guess the audio.")


class NoVideo(Exception):
    pass


class Folder:
    """An analysis folder and what's needed to work with its video."""

    def __init__(self, folder):
        self.path = Path(folder)
        self.run = json.loads((self.path / "run.json").read_text())
        self.mode = (self.path / "mode.txt").read_text().strip()
        got = self.run.get("download", {})
        self.offset = got.get("offset", 0.0)
        media = self.path / "media"
        # Gemini-only runs (the site blocked the download) have no video on disk.
        self.gemini_only = self.run.get("partial") == "gemini_only"
        if self.gemini_only:
            self.video_1080 = self.video_720 = None
        else:
            self.video_1080 = Path(got["video_1080"]) if "video_1080" in got else next(media.glob("source_1080*.mp4"))
            self.video_720 = Path(got["video_720"]) if "video_720" in got else media / "gemini_720.mp4"

    def load(self, name):
        p = self.path / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def pick_moments(folder: Folder, user_times: list[float] = ()) -> list[tuple[float, float, str]]:
    """Close-up windows, most important first: the user's times, Gemini's too-fast flags, spoken steps
    (at most MAX_SPOKEN_STEPS), major motion spikes, then the biggest hits. Overlapping windows are joined."""
    found = [(t, "user timestamp") for t in user_times]
    for cue in (folder.load("gemini_pass1.json") or {}).get("cues", []):
        if cue.get("too_fast"):
            found.append((cue["t"], "Gemini: too fast to judge"))
    # Spoken steps in a tutorial ("click the add menu"): the action is usually on screen right then.
    found += [(st["t"], f"spoken step: {st['text'][:60]}") for st in
              (folder.load("transcript.json") or {}).get("steps", [])[:MAX_SPOKEN_STEPS]]
    found += [(s["t"], "major motion spike") for s in (folder.load("motion.json") or {}).get("spikes", []) if s.get("major")]
    onsets = sorted((folder.load("beats.json") or {}).get("onsets", []), key=lambda o: -o["strength"])
    found += [(o["t"], "big hit") for o in onsets[:3] if o["strength"] >= merge.BIG_ONSET]

    windows: list[list] = []
    for t, why in found:
        a, b = t - WINDOW_BEFORE_S, t + WINDOW_AFTER_S
        a = max(a, folder.offset)
        for w in windows:
            if a < w[1] and b > w[0]:
                if max(b, w[1]) - min(a, w[0]) <= MAX_WINDOW_S:
                    w[0], w[1] = min(a, w[0]), max(b, w[1])
                    w[2] += f"; {why}"
                    break
                # Too long to join: keep only the part the other window doesn't cover.
                a, b = (w[1], b) if a >= w[0] else (a, w[0])
                if b - a < 1.0:
                    break
        else:
            if len(windows) < MAX_WINDOWS:
                windows.append([a, b, why])
    return sorted((round(a, 3), round(b, 3), why) for a, b, why in windows)


def run_closeups(folder, user_times: list[float] = ()) -> dict:
    """PC: every frame and tracking for each window. Gemini: all windows in one 24 fps request."""
    f = Folder(folder)
    windows = pick_moments(f, user_times)
    out = f.path / "frames" / "closeups"
    pc = []
    for a, b, why in windows:
        idx = dense_window(f.video_1080, out, a, b, f.offset)
        rows = track(f.video_1080, a, b, f.offset)
        name = f"tracking_{a:09.3f}".replace(".", "_") + ".json"
        (out / name).write_text(json.dumps(rows, indent=1))
        pc.append({"start": a, "end": b, "why": why, "frames": len(idx["frames"]), "sheets": idx["sheets"],
                   "tracking": f"frames/closeups/{name}"})
    result = {"windows": pc}
    if f.mode == modes.FULL and windows:
        from video_bridge.gemini.client import Gemini
        g = Gemini()
        data = g.closeups(_uploaded(f, g), [(a, b) for a, b, _ in windows], f.offset, f.path)
        result["gemini"] = {"windows": len(data["windows"]), **data["meta"]}
    (f.path / "closeups.json").write_text(json.dumps(result, indent=1))
    merge.merge(f.path)
    return result


def frames(folder, start: float, end: float, fps: float | None = None) -> dict:
    """Every frame (or `fps` a second) of any window, as numbered, timestamped contact sheets."""
    f = Folder(folder)
    if f.gemini_only:
        raise NoVideo("The video couldn't be downloaded here, so there are no frames to show. Use ask_gemini() for "
                      "a closer look, or ask the user for the video file (or to retry from their PC).")
    prefix = f"look_{start:09.3f}_{end:09.3f}".replace(".", "_")
    idx = contact_sheets(f.video_1080, f.path / "frames" / "looks", start, end, fps, f.offset, prefix)
    return {"frames": len(idx["frames"]), "first": idx["frames"][0]["t"] if idx["frames"] else None,
            "last": idx["frames"][-1]["t"] if idx["frames"] else None,
            "sheets": [str(f.path / "frames" / "looks" / s) for s in idx["sheets"]]}


def ask_gemini(folder, start: float, end: float, question: str, fps: float = CLOSEUP_FPS) -> dict:
    """A follow-up question to Gemini about one window only."""
    f = Folder(folder)
    if f.mode != modes.FULL:
        return {"mode": f.mode, "answer": LOCAL_ONLY_REPLY, "cues": []}
    from video_bridge.gemini.client import Gemini
    g = Gemini()
    video = f.run["source"] if f.gemini_only else _uploaded(f, g)
    data = g.ask(video, start, end, question, f.offset, fps)
    inside = [c for c in data["cues"] if start - WINDOW_SLACK_S <= c["t"] <= end + WINDOW_SLACK_S]
    dropped = len(data["cues"]) - len(inside)
    reply = {"answer": data["answer"], "cues": inside, "model": data["meta"]["model"]}
    notes = []
    if data.get("window_relative"):
        notes.append(f"Times in the answer text count from the start of this window: add {start} s. "
                     "Cue times are already in the video's time.")
    if dropped:
        notes.append(f"{dropped} cue(s) outside {start}-{end} s were dropped.")
    if notes:
        reply["note"] = " ".join(notes)
    log = f.path / "gemini_questions.json"
    history = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
    history.append({"start": start, "end": end, "question": question, **reply})
    log.write_text(json.dumps(history, indent=1, ensure_ascii=False), encoding="utf-8")
    return reply


def _uploaded(f: Folder, g):
    """Upload the 720p copy once and reuse it (Gemini keeps files for 48 hours)."""
    cache = f.path / "gemini_file.json"
    if cache.exists():
        name = json.loads(cache.read_text())["name"]
        try:
            file = g.client.files.get(name=name)
            if file.state.name == "ACTIVE":
                return file
        except Exception:  # noqa: BLE001 - expired or deleted: upload again
            pass
    file = g.upload(f.video_720)
    cache.write_text(json.dumps({"name": file.name, "uri": file.uri}))
    return file
