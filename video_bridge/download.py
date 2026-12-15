"""Download order, 1080p and 720p copies."""

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from video_bridge.probe import is_local

# Used when the user gives a start time but no end.
DEFAULT_WINDOW_S = 300
# A window of a video up to this long is cut on the PC from a whole download. yt-dlp's own downloader is far
# faster than --download-sections, which streams the window through ffmpeg at about 2x real time: for a 5 min
# window of a 40 min YouTube video, 18 s for the whole video (108 MB) + 31 s to cut, against 158 s.
# Longer videos, or ones of unknown length, still download just the window.
WHOLE_DOWNLOAD_MAX_S = 3600
# Firefox first: on Windows, yt-dlp can't decrypt Chrome cookies, and Edge locks its cookie file while open.
COOKIE_BROWSERS = ("firefox", "chrome", "edge")
FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"

_updated = False


class NeedLocalFile(Exception):
    """Every download route failed. The message asks the user for a local file."""


@dataclass
class Downloaded:
    video_1080: Path
    video_720: Path
    # Where t=0 of the downloaded clip sits in the original video, in seconds.
    offset: float
    method: str
    attempts: list[str] = field(default_factory=list)
    # False when the only copy we could get has no sound (Instagram often serves logged-out visitors video only).
    has_audio: bool = True


def download(source: str, out_dir: Path, start: float | None = None, end: float | None = None,
             duration: float | None = None) -> Downloaded:
    """Get a 1080p copy for local frames and a 720p copy for Gemini. duration: the video's length, if known."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = _ffmpeg()
    if start is not None or end is not None:
        start = start or 0.0
        end = end if end is not None else start + DEFAULT_WINDOW_S
        if end <= start:
            raise ValueError(f"End ({end}s) must be after start ({start}s).")

    if is_local(source):
        src = Path(source).expanduser()
        if start is not None:
            src = _cut(ffmpeg, src, out_dir / "source_1080.mp4", start, end)
        return Downloaded(src, _make_720(ffmpeg, src, out_dir), start or 0.0, "local file", has_audio=has_audio(src))

    attempts: list[str] = []
    whole = start is not None and duration is not None and duration <= WHOLE_DOWNLOAD_MAX_S
    path, method = _fetch(source, out_dir, None if whole else start, None if whole else end, attempts)
    if path is None:
        tried = "\n".join(f"  - {a}" for a in attempts)
        raise NeedLocalFile(
            f"I couldn't download {source}.\nTried:\n{tried}\n"
            "Please send the video as a local file (a screen recording or a saved copy) and give me its path."
        )
    if start is not None and (whole or method == "cobalt"):
        full = path
        path = _cut(ffmpeg, full, out_dir / "source_1080.mp4", start, end)
        full.unlink(missing_ok=True)  # the whole video can be large; only the window is used from here
        method += " (whole video, window cut on the PC)"
    return Downloaded(path, _make_720(ffmpeg, path, out_dir), start or 0.0, method, attempts,
                      has_audio=has_audio(path))


def download_audio(source: str, out_dir: Path) -> Path:
    """Just the sound of the whole video (small and quick), e.g. to transcribe a long video before picking windows."""
    if is_local(source):
        return Path(source).expanduser()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    attempts: list[str] = []
    path, _ = _fetch(source, out_dir, None, None, attempts, audio=True)
    if path is None:
        raise NeedLocalFile(f"I couldn't download the audio of {source}. Tried: " + "; ".join(attempts))
    return path


def _fetch(url, out_dir, start, end, attempts, audio=False):
    global _updated
    routes = [("yt-dlp", None)]
    if cookie_file := os.environ.get("VIDEO_BRIDGE_COOKIES"):
        routes.append(("yt-dlp with cookies.txt", Path(cookie_file)))
    routes += [(f"yt-dlp with {b} cookies", b) for b in _browsers()]
    silent = None  # a copy without sound, kept in case no route gets one with sound
    for name, browser in routes:
        path, err = _ytdlp(url, out_dir, start, end, browser, audio)
        if path is None and not _updated:
            # Sites break yt-dlp often, so update once and retry before moving down the list.
            _updated = True
            attempts.append(f"{name}: {err} (updating yt-dlp and retrying)")
            _update_ytdlp()
            path, err = _ytdlp(url, out_dir, start, end, browser, audio)
        if path and not audio and not has_audio(path):
            # Logged-out Instagram often gives video only; a logged-in browser may get the sound.
            attempts.append(f"{name}: video only, no sound")
            if silent is None:
                silent = (path.replace(path.with_name("source_1080_silent" + path.suffix)), name)
            continue
        if path:
            attempts.append(f"{name}: ok")
            return path, name
        attempts.append(f"{name}: {err}")

    cobalt = os.environ.get("COBALT_URL")
    if cobalt and not audio:
        try:
            path = _cobalt(cobalt, url, out_dir)
            attempts.append("cobalt: ok")
            return path, "cobalt"
        except Exception as e:  # noqa: BLE001 - any failure moves us to the next route
            attempts.append(f"cobalt: {e}")
    else:
        attempts.append("cobalt: skipped (COBALT_URL not set)")
    if silent:
        return silent[0], silent[1] + " (no sound)"
    return None, None


def has_audio(path: Path) -> bool:
    """Whether the file has a sound track (True if ffprobe isn't there to say)."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return True
    proc = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                           "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return proc.returncode != 0 or bool(proc.stdout.strip())


def _ytdlp(url, out_dir, start, end, browser: str | Path | None, audio=False):
    name = "audio" if audio else "source_1080"
    for old in out_dir.glob(f"{name}.*"):
        old.unlink()
    cmd = [sys.executable, "-m", "yt_dlp", url, "--no-playlist", "--quiet", "--no-warnings", "--no-progress",
           "-o", str(out_dir / f"{name}.%(ext)s"), "--print", "after_move:filepath"]
    cmd += ["-f", "ba/b"] if audio else ["-f", FORMAT, "--merge-output-format", "mp4"]
    if start is not None:
        cmd += ["--download-sections", f"*{start}-{end}", "--force-keyframes-at-cuts"]
    if isinstance(browser, Path):
        cmd += ["--cookies", str(browser)]
    elif browser:
        cmd += ["--cookies-from-browser", browser]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    if proc.returncode == 0 and lines and Path(lines[-1]).is_file():
        return Path(lines[-1]), None
    errors = [l for l in proc.stderr.splitlines() if "ERROR" in l] or proc.stderr.strip().splitlines()[-1:]
    if not errors:
        return None, f"exit code {proc.returncode}"
    return None, errors[-1].replace("ERROR: ", "").split(" (caused by")[0]


def _update_ytdlp():
    # yt-dlp installed through pip can't self-update with -U, so update it with pip.
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp"], capture_output=True)


def _browsers():
    custom = os.environ.get("VIDEO_BRIDGE_BROWSERS")
    return tuple(b.strip() for b in custom.split(",") if b.strip()) if custom else COOKIE_BROWSERS


def _cobalt(instance, url, out_dir):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key := os.environ.get("COBALT_API_KEY"):
        headers["Authorization"] = f"Api-Key {key}"
    req = urllib.request.Request(instance.rstrip("/") + "/", headers=headers, method="POST",
                                 data=json.dumps({"url": url, "videoQuality": "1080"}).encode())
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if body.get("status") not in ("tunnel", "redirect"):
        raise RuntimeError(body.get("error", {}).get("code") or f"status {body.get('status')}")
    path = out_dir / "source_1080.mp4"
    with urllib.request.urlopen(body["url"], timeout=300) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)
    return path


def _ffmpeg():
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg isn't installed. Install it with: winget install ffmpeg")
    return path


def _cut(ffmpeg, src, dst, start, end):
    if src.resolve() == dst.resolve():
        dst = dst.with_name("source_1080_cut.mp4")
    _run(ffmpeg, ["-ss", str(start), "-to", str(end), "-i", str(src),
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", str(dst)])
    return dst


def _make_720(ffmpeg, src, out_dir):
    dst = out_dir / "gemini_720.mp4"
    _run(ffmpeg, ["-i", str(src), "-vf", "scale=-2:'min(720,ih)'",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", str(dst)])
    return dst


def _run(ffmpeg, args):
    proc = subprocess.run([ffmpeg, "-y", "-v", "error", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-500:]}")
