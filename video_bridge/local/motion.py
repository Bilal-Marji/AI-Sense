"""OpenCV motion spikes + tracking.

Speeds are in frame widths per second, so they read the same at any resolution:
0.5 means something crosses half the frame in one second. Pixel values are in the
source video's full resolution.
"""

import json
from pathlib import Path

import cv2
import numpy as np
from scipy.signal import find_peaks

from video_bridge.local.frames import _size, iter_frames

# 160 px at up to 30 fps found the same spikes and cuts as 256 px on a 5-minute test clip,
# in 67 s instead of 174 s.
CURVE_WIDTH = 160
CURVE_MAX_FPS = 30
# Spikes marked "major" (candidates for the close-up pass): the strongest, at most this many a minute.
MAJOR_PER_MINUTE = 2
TRACK_WIDTH = 480
# A pixel has "changed" when it moves by more than this (0-255).
CHANGE_LEVEL = 20
# Unexplained frames closer together than this belong to one cut or transition (2 skipped frames at 30 fps).
RUN_GAP_S = 0.12


def motion_curve(video: Path, start: float | None = None, end: float | None = None, offset: float = 0.0) -> list[dict]:
    """Per-frame motion: total, camera (shared pan/tilt) and local (things moving on their own)."""
    fps = min(_fps(video), CURVE_MAX_FPS)
    curve, prev, prev_t = [], None, None
    for t, frame in iter_frames(video, start, end, fps, offset, CURVE_WIDTH):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if prev is not None:
            dt = t - prev_t
            flow = _flow(prev, gray)
            if _is_cut(prev, gray, flow):
                curve.append({"t": t, "cut": True})
            else:
                w = gray.shape[1]
                camera = np.median(flow.reshape(-1, 2), axis=0)
                curve.append({
                    "t": t,
                    "total": _r(np.linalg.norm(flow, axis=2).mean() / w / dt),
                    "camera": _r(np.linalg.norm(camera) / w / dt),
                    "local": _r(np.linalg.norm(flow - camera, axis=2).mean() / w / dt),
                })
        prev, prev_t = gray, t
    return curve


def spikes(curve: list[dict], min_gap_s: float = 0.25) -> list[dict]:
    """Moments where motion jumps well above the clip's usual level."""
    points = [p for p in curve if not p.get("cut")]
    if len(points) < 5:
        return []
    total = np.array([p["total"] for p in points])
    median = float(np.median(total))
    mad = float(np.median(np.abs(total - median))) or 1e-3
    fps = 1 / max(np.median(np.diff([p["t"] for p in points])), 1e-3)
    # At least 4 MADs above normal, and fast enough to matter (5% of the frame per second).
    peaks, _ = find_peaks(total, height=max(median + 4 * mad, 0.05), distance=max(1, int(min_gap_s * fps)))
    out = []
    for i in peaks:
        # The spike runs while motion stays above half its peak.
        lo, hi = i, i
        while lo > 0 and total[lo - 1] > total[i] / 2:
            lo -= 1
        while hi < len(total) - 1 and total[hi + 1] > total[i] / 2:
            hi += 1
        p = points[i]
        if out and points[lo]["t"] <= out[-1]["end"]:
            if p["total"] > out[-1]["speed"]:
                out[-1].update(t=p["t"], speed=p["total"], vs_normal=_r(total[i] / max(median, 1e-3)))
            out[-1]["end"] = max(out[-1]["end"], points[hi]["t"])
            continue
        out.append({"t": p["t"], "start": points[lo]["t"], "end": points[hi]["t"], "speed": p["total"],
                    "kind": "camera" if p["camera"] > p["local"] else "object", "vs_normal": _r(total[i] / max(median, 1e-3))})
    minutes = (points[-1]["t"] - points[0]["t"]) / 60
    keep = max(1, round(minutes * MAJOR_PER_MINUTE))
    strongest = {id(x) for x in sorted(out, key=lambda x: -x["speed"])[:keep]}
    for x in out:
        x["major"] = id(x) in strongest
    return out


def track(video: Path, start: float, end: float, offset: float = 0.0) -> list[dict]:
    """Frame-by-frame tracking for a close-up window: camera shift and the main moving region.

    Points are tracked with pyramidal Lucas-Kanade. The camera shift is the median movement
    of an even grid of points; points that move differently from it make up the moving region.
    """
    src_w, _ = _size(video)
    rows, prev, prev_t, scale = [], None, None, None
    for t, frame in iter_frames(video, start, end, None, offset, TRACK_WIDTH):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        scale = scale or src_w / gray.shape[1]
        row = {"t": t}
        if prev is not None:
            # Corners find the moving things; an even grid makes sure the background is covered,
            # so the camera estimate isn't pulled along by one big moving object.
            h, w = gray.shape
            gy, gx = np.mgrid[12:h:24, 12:w:24]
            grid = np.stack([gx.ravel(), gy.ravel()], axis=1).astype(np.float32)
            corners = cv2.goodFeaturesToTrack(prev, maxCorners=300, qualityLevel=0.01, minDistance=6)
            pts = np.concatenate([grid, corners.reshape(-1, 2)]) if corners is not None else grid
            old_p, new_p, is_grid = _track_points(prev, gray, pts, len(grid))
            if len(old_p):
                d = new_p - old_p
                camera = np.median(d[is_grid], axis=0) if is_grid.any() else np.median(d, axis=0)
                row["camera_px"] = [_r(camera[0] * scale), _r(camera[1] * scale)]
                own = d - camera
                moving = np.linalg.norm(own, axis=1) > 1.5
                if moving.sum() >= 3:
                    p = new_p[moving]
                    x0, y0 = p.min(axis=0)
                    x1, y1 = p.max(axis=0)
                    move = np.median(own[moving], axis=0)
                    row["region"] = {
                        "box_px": [round(v * scale) for v in (x0, y0, x1 - x0, y1 - y0)],
                        "center_px": [round(float(np.median(p[:, 0])) * scale), round(float(np.median(p[:, 1])) * scale)],
                        "move_px": [_r(move[0] * scale), _r(move[1] * scale)],
                        "speed": _r(np.linalg.norm(move) / gray.shape[1] / (t - prev_t)),
                        "points": int(moving.sum()),
                    }
        rows.append(row)
        prev, prev_t = gray, t
    return rows


def write_motion(video: Path, out_dir: Path, offset: float = 0.0) -> dict:
    curve = motion_curve(video, offset=offset)
    runs = cut_runs([p["t"] for p in curve if p.get("cut")])
    data = {"units": "speed in frame widths per second", "spikes": spikes(curve),
            "cuts": [r["start"] for r in runs],
            # Several unexplained frames in a row: a whip, flash or glitch transition rather than a hard cut.
            "transitions": [r for r in runs if r["frames"] > 1], "curve": curve}
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    Path(out_dir, "motion.json").write_text(json.dumps(data, indent=1))
    return data


def cut_runs(times: list[float], max_gap: float = RUN_GAP_S) -> list[dict]:
    """Frames in a row that motion can't explain are one event (a blur whip or flash marks every frame of it)."""
    runs = []
    for t in times:
        if runs and t - runs[-1]["end"] <= max_gap:
            runs[-1]["end"] = t
            runs[-1]["frames"] += 1
        else:
            runs.append({"start": t, "end": t, "frames": 1})
    return runs


def _track_points(a, b, pts, n_grid):
    """Lucas-Kanade forward and back; keep only points that return to where they started."""
    p0 = pts.reshape(-1, 1, 2)
    p1, ok1, _ = cv2.calcOpticalFlowPyrLK(a, b, p0, None, winSize=(21, 21), maxLevel=4)
    back, ok2, _ = cv2.calcOpticalFlowPyrLK(b, a, p1, None, winSize=(21, 21), maxLevel=4)
    good = (ok1.ravel() == 1) & (ok2.ravel() == 1) & (np.linalg.norm((back - p0).reshape(-1, 2), axis=1) < 1.0)
    is_grid = np.arange(len(pts)) < n_grid
    return p0.reshape(-1, 2)[good], p1.reshape(-1, 2)[good], is_grid[good]


def _is_cut(a, b, flow):
    """A cut (or flash) changes most of the frame in a way motion can't explain.

    Warp b back onto a along the flow. For real motion that undoes most of the change;
    for a cut it doesn't.
    """
    changed = (cv2.absdiff(a, b) > CHANGE_LEVEL).mean()
    if changed < 0.5:
        return False
    h, w = a.shape
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    warped = cv2.remap(b, xs + flow[..., 0], ys + flow[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return (cv2.absdiff(a, warped) > CHANGE_LEVEL).mean() > 0.5 * changed


def _flow(a, b):
    return cv2.calcOpticalFlowFarneback(a, b, None, 0.5, 3, 13, 2, 5, 1.1, 0)


def _fps(video):
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.release()
    return fps


def _r(x):
    return round(float(x), 4)
