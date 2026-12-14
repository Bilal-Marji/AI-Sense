"""yt-dlp --dump-json probe and mode choice."""

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yt_dlp

# Reels, TikToks and Shorts are taken whole.
SHORT_VIDEO_S = 180


@dataclass
class ProbeInfo:
    source: str
    is_local: bool
    title: str
    duration: float | None
    platform: str
    chapters: list[dict] = field(default_factory=list)
    caption_langs: list[str] = field(default_factory=list)
    # Set when the probe failed. download() still tries every route.
    error: str | None = None


def parse_time(value) -> float | None:
    """'23:38', '1:02:03', '84.2', '84.2s' or a number -> seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower().removesuffix("s")
    if not re.fullmatch(r"\d+(\.\d+)?(:\d{1,2}(\.\d+)?){0,2}", text):
        raise ValueError(f"Can't read the time {value!r}. Use seconds or mm:ss or hh:mm:ss.")
    seconds = 0.0
    for part in text.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def is_local(source: str) -> bool:
    return not re.match(r"^https?://", source, re.I) and Path(source).expanduser().is_file()


def probe(source: str) -> ProbeInfo:
    """Length, title, chapters and captions, without downloading."""
    if is_local(source):
        path = Path(source).expanduser()
        return ProbeInfo(source=str(path), is_local=True, title=path.stem,
                         duration=_local_duration(path), platform="local")

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(source, download=False)
    except yt_dlp.utils.DownloadError as e:
        return ProbeInfo(source=source, is_local=False, title="", duration=None, platform="",
                         error=str(e).replace("ERROR: ", ""))
    captions = {**(info.get("automatic_captions") or {}), **(info.get("subtitles") or {})}
    return ProbeInfo(
        source=info.get("webpage_url") or source,
        is_local=False,
        title=info.get("title") or "",
        duration=info.get("duration"),
        platform=(info.get("extractor_key") or info.get("extractor") or "").lower(),
        chapters=[{"start": c["start_time"], "end": c["end_time"], "title": c.get("title", "")}
                  for c in info.get("chapters") or []],
        caption_langs=sorted(captions),
    )


def choose_mode(info: ProbeInfo, start: float | None = None, end: float | None = None) -> str:
    """'whole', 'window' (only start-end) or 'scan' (read chapters and transcript first)."""
    if start is not None or end is not None:
        return "window"
    if info.duration is None or info.duration <= SHORT_VIDEO_S:
        return "whole"
    return "scan"


def _local_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        return None
