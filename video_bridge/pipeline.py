"""The full analyze() run: probe, download, then Gemini and the PC side at the same time, then merge."""

import json
import re
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from video_bridge import closeup, merge, modes
from video_bridge.download import NeedLocalFile, download, download_audio
from video_bridge.probe import choose_mode, parse_time, probe

# Longer than this with no start/end: return chapters and the transcript so Claude (or the user) picks windows.
MAX_WHOLE_S = 600

FILE_NOTES = {
    "cue_sheet.json": "Start here. One timeline: each line is perceived (Gemini), measured (PC) or perceived + measured.",
    "gemini_pass1.json": "Gemini watching the video: what's on screen, motion, easing, VFX, transitions, sync.",
    "gemini_audio.json": "Gemini listening only: every sound layer, when it enters and leaves, mood.",
    "beats.json": "BPM, every beat time and every onset (hit) with its strength 0-1.",
    "loudness.json": "Loudness in dBFS every 0.1 s.",
    "scenes.json": "Scene cuts.",
    "transcript.json": "What is said, with segment and word times; 'steps' are spoken instructions (close-up moments).",
    "motion.json": ("Motion speed over time, spikes (fast moves; 'major' ones are close-up candidates), cuts, and "
                    "'transitions': spans of several changed frames in a row (whips, flashes, glitches)."),
    "frames/": "Contact sheets: numbered, timestamped thumbnails. overview_index.json lists every frame.",
    "closeups.json": "Close-up windows: why each was picked, every frame (frames/closeups/) and motion tracking.",
    "gemini_closeup.json": "Gemini at 24 fps on each close-up window: frame-by-frame motion, easing, sync.",
    "gemini_questions.json": "Follow-up questions asked with ask_gemini() and the answers.",
    "run.json": "How the run went: mode, timings, warnings.",
}


def analyze(source: str, request: str = "", start=None, end=None, local: bool = False,
            out_dir: Path | None = None, moments: list = ()) -> dict:
    """moments: times the user pointed at (e.g. "the drop at 1:12"), for the close-up pass."""
    t0 = time.time()
    start, end = parse_time(start), parse_time(end)
    out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="video_bridge_"))
    out.mkdir(parents=True, exist_ok=True)
    mode, why = modes.choose(local)
    run = {"source": source, "request": request, "mode": mode, "mode_reason": why, "steps": {}, "warnings": []}

    info = probe(source)
    run["title"], run["duration"] = info.title, info.duration
    if choose_mode(info, start, end) == "scan" and info.duration > MAX_WHOLE_S:
        return _choose_window(info, out)

    with ThreadPoolExecutor(max_workers=3) as gemini_pool:
        gem = {}
        if mode == modes.FULL and info.platform == "youtube":
            # Gemini can read a public YouTube link itself, so both calls start before our download finishes.
            gem["pass1"] = gemini_pool.submit(_timed, _pass1_youtube, info.source, out, start, end)
            gem["audio"] = gemini_pool.submit(_timed, _audio_youtube, info.source, out, start, end)

        try:
            t = time.time()
            got = download(source, out / "media", start, end, info.duration)
            run["steps"]["download"] = round(time.time() - t, 1)
            run["download"] = {"method": got.method, "offset": got.offset, "has_audio": got.has_audio,
                               "video_1080": str(got.video_1080), "video_720": str(got.video_720)}
            if not got.has_audio:
                run["no_sound"] = True
                run["warnings"].append(NO_SOUND_NOTE)
        except NeedLocalFile as e:
            if gem:
                # Gemini is reading the YouTube link itself, so its half of the analysis can still come back.
                for name, f in gem.items():
                    _collect(f"gemini_{name}", f, run)
                if any((out / f"gemini_{n}.json").exists() for n in gem):
                    return _gemini_only(out, run, mode, start, str(e), t0)
            return {"status": "need_file", "folder": str(out), "message": str(e)}

        if mode == modes.FULL and not gem:
            gem["pass1"] = gemini_pool.submit(_timed, _pass1_upload, got.video_720, out, got.offset)
            if got.has_audio:  # nothing to listen to otherwise; save the request
                gem["audio"] = gemini_pool.submit(_timed, _audio, got.video_720, out, got.offset)

        # The PC side runs in separate processes so the measuring jobs really run side by side.
        dur = info.duration or 60
        with ProcessPoolExecutor(max_workers=5) as pc:
            local_jobs = {} if not got.has_audio else {
                # Submitted first: on a CPU it's the slowest job.
                "transcript": pc.submit(_timed, _transcript, got.video_1080, out, got.offset),
                "beats": pc.submit(_timed, _beats, got.video_1080, out, got.offset),
            }
            local_jobs |= {
                "scenes": pc.submit(_timed, _scenes, got.video_720, out, got.offset),
                "motion": pc.submit(_timed, _motion, got.video_720, out, got.offset),
                "frames": pc.submit(_timed, _overview, got.video_1080, out, got.offset, dur),
            }
            for name, f in local_jobs.items():
                _collect(name, f, run)

        uploads = {"pass1": _pass1_upload, "audio": _audio}
        for name, f in gem.items():
            if not _collect(f"gemini_{name}", f, run) and info.platform == "youtube":
                # The direct link failed (private, age-gated...): upload our own copy instead.
                retry = gemini_pool.submit(_timed, uploads[name], got.video_720, out, got.offset)
                if _collect(f"gemini_{name}", retry, run):
                    run["warnings"].append(f"gemini_{name}: the YouTube link didn't work, so the downloaded copy was used")

    merge.merge(out)
    (out / "mode.txt").write_text(mode)
    (out / "run.json").write_text(json.dumps(run, indent=1))
    try:
        t = time.time()
        close = closeup.run_closeups(out, [parse_time(m) for m in moments])
        run["steps"]["closeups"] = round(time.time() - t, 1)
        run["closeups"] = {"windows": len(close["windows"]), **close.get("gemini", {})}
    except Exception as e:  # noqa: BLE001 - the main analysis is still useful without close-ups
        run["warnings"].append(f"closeups failed: {type(e).__name__}: {str(e)[:300]}")
    sheet = merge.merge(out)
    run["steps"]["total"] = round(time.time() - t0, 1)
    (out / "mode.txt").write_text(mode)
    (out / "run.json").write_text(json.dumps(run, indent=1))
    _manifest(out, run)
    res = {"status": "ok", "folder": str(out), "mode": mode, "bpm": sheet["bpm"], "labels": sheet["labels"],
           "seconds": run["steps"], "warnings": run["warnings"],
           "note": modes.LOCAL_ONLY_NOTE if mode == modes.LOCAL_ONLY else None}
    if not got.has_audio:
        res["no_sound"] = True
    return with_next_step(res, request)


# Words that mean the user wants something built from the video, not just explained.
_MAKE = re.compile(r"\b(make|making|remake|recreate|re-create|replicate|rebuild|build|create|copy|script|"
                   r"blender|resolve|after effects|premiere|template|my edit|my music|my track|my footage)\b", re.I)

MAKE_NOTE = (
    "Before you build anything: unless the user already said which music and which footage or images to use, your "
    "next reply is a short summary of what this part of the video makes, then that question. Ask even if the video "
    "is a tutorial with no music, even if the audio pass failed, and even if you could use placeholders: placeholders "
    "for their images, logo or footage count as building without asking. When they send music, run measure_track on "
    "it and time the build to their beats. Only build on the video's own timing if they say there's no music or to "
    "go ahead without it."
)


def with_next_step(res: dict, request: str) -> dict:
    """E2: asked to make something, Claude built it at once with placeholder footage and made-up timing. The tool
    result is read right before building, so the reminder goes here as well as in SKILL.md."""
    if request and _MAKE.search(request):
        res["next_step"] = MAKE_NOTE
    return res


NO_SOUND_NOTE = (
    "No sound: this copy of the video has no audio track (Instagram often serves logged-out downloads "
    "video only), so there is no beat, onset, loudness or transcript data and Gemini heard nothing. "
    "Visual cuts and motion are still measured. Don't describe or time anything to the music. If the sound "
    "matters, ask the user for the file with sound (a saved copy or a screen recording with audio), or for the "
    "song itself to measure with measure_track."
)


GEMINI_ONLY_NOTE = (
    "Gemini-only: the site blocked the download here (common from cloud servers), so there are no PC "
    "measurements: no exact beat/cut times, no frames, no transcript, no close-ups. Times are Gemini's and "
    "can be a second or more off. ask_gemini() still works. For exact timing, analyze it on the user's PC "
    "or ask them for the file."
)


def _gemini_only(out, run, mode, start, blocked, t0) -> dict:
    run["partial"] = "gemini_only"
    run["download"] = {"offset": start or 0.0, "blocked": blocked[:500]}
    run["warnings"].append(GEMINI_ONLY_NOTE)
    sheet = merge.merge(out)
    run["steps"]["total"] = round(time.time() - t0, 1)
    (out / "mode.txt").write_text(mode)
    (out / "run.json").write_text(json.dumps(run, indent=1))
    _manifest(out, run)
    return with_next_step({"status": "ok", "partial": "gemini_only", "folder": str(out), "mode": mode, "bpm": None,
                            "labels": sheet["labels"], "seconds": run["steps"], "warnings": run["warnings"],
                            "note": GEMINI_ONLY_NOTE}, run["request"])


def _choose_window(info, out) -> dict:
    """A long video with no time given: transcribe its audio so the right part can be picked by what's said."""
    reply = {"status": "choose_window", "folder": str(out), "title": info.title, "duration": info.duration,
             "chapters": info.chapters}
    try:
        t = time.time()
        audio = download_audio(info.source, out / "media")
        data = _transcript(audio, out, 0.0)
        reply["transcript"] = str(out / "transcript.json")
        reply["transcript_seconds"] = round(time.time() - t, 1)
        reply["spoken_lines"] = data["lines"]
    except Exception as e:  # noqa: BLE001 - chapters alone still help
        reply["warning"] = f"no transcript: {type(e).__name__}: {str(e)[:200]}"
    reply["message"] = ("Long video and no time given. Pick start and end (at most a few minutes) from the chapters "
                        "and transcript.json, or ask the user, then call analyze again with them.")
    return reply


def _collect(name, future, run) -> bool:
    try:
        seconds, summary = future.result()
        run["steps"][name] = seconds
        if summary:
            run[name] = summary
        return True
    except Exception as e:  # noqa: BLE001 - one failed side mustn't sink the rest
        # 1000, not 300: AllModelsBusy lists every model attempt, and 300 cut off the last one mid-word.
        run["warnings"].append(f"{name} failed: {type(e).__name__}: {str(e)[:1000]}")
        return False


def _timed(fn, *args):
    t = time.time()
    summary = fn(*args)
    return round(time.time() - t, 1), summary


# Top-level so worker processes can import them.

def _beats(video, out, offset):
    from video_bridge.local.beats import measure
    s = measure(video, out, offset)
    return {"bpm": s["bpm"], "alt_bpm": s["alt_bpm"], "onsets": s["onsets"]}


def _transcript(media, out, offset):
    from video_bridge.local.transcript import write_transcript
    d = write_transcript(media, out, offset)
    return {"lines": len(d["segments"]), "steps": len(d["steps"]), "model": d["model"], "language": d["language"]}


def _scenes(video, out, offset):
    from video_bridge.local.scenes import write_scenes
    return {"scenes": len(write_scenes(video, out, offset))}


def _motion(video, out, offset):
    from video_bridge.local.motion import write_motion
    d = write_motion(video, out, offset)
    return {"spikes": len(d["spikes"]), "major": sum(s["major"] for s in d["spikes"])}


def _overview(video, out, offset, duration):
    from video_bridge.local.frames import contact_sheets
    fps = 1.0 if duration <= 120 else 0.5 if duration <= 600 else 0.2
    idx = contact_sheets(video, out / "frames", fps=fps, offset=offset, prefix="overview")
    return {"frames": len(idx["frames"]), "sheets": len(idx["sheets"]), "fps": fps}


def _pass1_youtube(url, out, start, end):
    from video_bridge.gemini.client import Gemini
    g = Gemini()
    d = g.pass1_youtube(url, out, start, end)
    return {"cues": len(d["cues"]), **d["meta"]}


def _pass1_upload(video, out, offset):
    from video_bridge.gemini.client import Gemini
    d = Gemini().pass1(video, out, offset)
    return {"cues": len(d["cues"]), **d["meta"]}


def _audio_youtube(url, out, start, end):
    from video_bridge.gemini.client import Gemini
    d = Gemini().audio_youtube(url, out, start, end)
    return {"cues": len(d["cues"]), **d["meta"]}


def _audio(video, out, offset):
    from video_bridge.gemini.client import Gemini
    d = Gemini().audio(video, out, offset)
    return {"cues": len(d["cues"]), **d["meta"]}


def _manifest(out, run):
    lines = [f"# {run.get('title') or run['source']}", "",
             f"Mode: **{run['mode']}** ({run['mode_reason']}). Request: {run['request'] or '(none)'}", ""]
    if run["mode"] == modes.LOCAL_ONLY:
        lines += [modes.LOCAL_ONLY_NOTE, ""]
    if run["warnings"]:
        lines += ["Warnings:", *[f"- {w}" for w in run["warnings"]], ""]
    lines += ["All times are seconds in the original video's time.", "", "| File | What it is |", "| --- | --- |"]
    for name, note in FILE_NOTES.items():
        if (out / name.rstrip("/")).exists():
            lines.append(f"| `{name}` | {note} |")
    (out / "MANIFEST.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
