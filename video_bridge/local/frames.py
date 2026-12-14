"""Contact sheets and dense frame windows.

Times passed in and written out are in the original video's time. `offset` is where
t=0 of the downloaded clip sits in the original (see download.Downloaded.offset).
"""

import json
import queue
import re
import shutil
import subprocess
import threading
from pathlib import Path

import cv2
import numpy as np

# Claude scales images down past about 1600 px, so sheets stay inside that.
SHEET_MAX_PX = 1600
LABEL_H = 28


def iter_frames(video: Path, start: float | None = None, end: float | None = None,
                fps: float | None = None, offset: float = 0.0, width: int | None = None):
    """Yield (original_time, frame) for every decoded frame, or `fps` frames a second.

    `width` scales frames down (keeping the aspect ratio) for faster analysis.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg isn't installed. Install it with: winget install ffmpeg")
    full = _size(video)
    width, height = _scaled(*full, width)
    clip_start = max(0.0, (start or offset) - offset)
    cmd = [ffmpeg, "-v", "info", "-nostats", "-copyts", "-ss", f"{clip_start:.6f}"]
    if end is not None:
        cmd += ["-to", f"{end - offset:.6f}"]
    filters = ([f"fps={fps}"] if fps else []) + ([f"scale={width}:{height}"] if (width, height) != full else [])
    filters.append("showinfo")
    cmd += ["-i", str(video), "-an", "-vf", ",".join(filters), "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]

    # Frame times come from showinfo on stderr, read on a thread so neither pipe blocks.
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    times: queue.Queue = queue.Queue()

    def read_times():
        for line in proc.stderr:
            if m := re.search(rb"pts_time:\s*(-?[\d.]+)", line):
                times.put(float(m.group(1)))
        times.put(None)

    threading.Thread(target=read_times, daemon=True).start()
    size = width * height * 3
    try:
        while len(chunk := proc.stdout.read(size)) == size:
            t = times.get(timeout=60)
            if t is None:
                break
            yield round(t + offset, 4), np.frombuffer(chunk, np.uint8).reshape(height, width, 3)
    finally:
        proc.kill()
        proc.wait()


def contact_sheets(video: Path, out_dir: Path, start: float | None = None, end: float | None = None,
                   fps: float | None = None, offset: float = 0.0, prefix: str = "sheet",
                   save_frames: bool = False) -> dict:
    """Numbered, timestamped contact sheets. fps=None keeps every frame (no dedup)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    width, height = _size(video)
    cols, rows, thumb_w = _grid(width, height)
    thumb_h = round(thumb_w * height / width)
    per_sheet = cols * rows

    index = {"video": str(video), "start": start, "end": end, "fps": fps or "all", "frames": [], "sheets": []}
    sheet, n = None, 0
    for n, (t, frame) in enumerate(iter_frames(video, start, end, fps, offset), start=1):
        slot = (n - 1) % per_sheet
        if slot == 0:
            if sheet is not None:
                _save(sheet, out_dir, prefix, index)
            sheet = np.full((rows * (thumb_h + LABEL_H), cols * thumb_w, 3), 24, np.uint8)
        y, x = (slot // cols) * (thumb_h + LABEL_H), (slot % cols) * thumb_w
        sheet[y:y + thumb_h, x:x + thumb_w] = cv2.resize(frame, (thumb_w, thumb_h), interpolation=cv2.INTER_AREA)
        cv2.putText(sheet, f"#{n:04d}  {_clock(t)}", (x + 6, y + thumb_h + 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        entry = {"n": n, "t": t, "sheet": f"{prefix}_{len(index['sheets']) + 1:03d}.jpg", "cell": slot + 1}
        if save_frames:
            entry["file"] = f"{prefix}_frame_{n:04d}.jpg"
            cv2.imwrite(str(out_dir / entry["file"]), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        index["frames"].append(entry)
    if sheet is not None:
        _save(sheet, out_dir, prefix, index)
    (out_dir / f"{prefix}_index.json").write_text(json.dumps(index, indent=1))
    return index


def dense_window(video: Path, out_dir: Path, start: float, end: float, offset: float = 0.0) -> dict:
    """Every frame of a short window (1 to 3 s), as sheets plus full-size frames."""
    prefix = f"window_{start:09.3f}".replace(".", "_")
    return contact_sheets(video, out_dir, start, end, None, offset, prefix, save_frames=True)


def _scaled(w, h, width):
    if not width or width >= w:
        return w, h
    return width, max(2, round(h * width / w / 2) * 2)


def _grid(width, height):
    # Landscape: 4 x 4 grid. Portrait: 6 x 2, so the sheet stays wide rather than tall.
    cols, rows = (4, 4) if width >= height else (6, 2)
    thumb_w = SHEET_MAX_PX // cols
    thumb_h = thumb_w * height / width
    if rows * (thumb_h + LABEL_H) > SHEET_MAX_PX:
        thumb_w = int((SHEET_MAX_PX / rows - LABEL_H) * width / height)
    return cols, rows, thumb_w


def _save(sheet, out_dir, prefix, index):
    name = f"{prefix}_{len(index['sheets']) + 1:03d}.jpg"
    cv2.imwrite(str(out_dir / name), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])
    index["sheets"].append(name)


def _clock(t):
    m, s = divmod(t, 60)
    return f"{int(m):02d}:{s:06.3f}"


def _size(video):
    """Display size, after any rotation in the file's metadata (ffmpeg applies it)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:stream_side_data=rotation", "-of", "json", str(video)],
                         capture_output=True, text=True)
    try:
        stream = json.loads(out.stdout)["streams"][0]
    except (KeyError, IndexError, json.JSONDecodeError):
        raise RuntimeError(f"Can't open {video}") from None
    w, h = stream["width"], stream["height"]
    rotation = next((int(d["rotation"]) for d in stream.get("side_data_list", []) if "rotation" in d), 0)
    return (h, w) if abs(rotation) % 180 == 90 else (w, h)
