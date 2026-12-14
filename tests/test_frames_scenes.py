import subprocess

import cv2
import numpy as np
import pytest

from video_bridge.local.frames import SHEET_MAX_PX, contact_sheets, dense_window, iter_frames
from video_bridge.local.scenes import scene_cuts


def test_s3_dense_window_every_frame(clip_30fps, tmp_path):
    """S3: a 2 s window of a 30 fps clip gives 60 numbered, timestamped frames in sheets."""
    index = dense_window(clip_30fps, tmp_path, start=4.0, end=6.0)
    frames = index["frames"]
    assert [f["n"] for f in frames] == list(range(1, 61))
    assert frames[0]["t"] == pytest.approx(4.0, abs=0.001)
    gaps = np.diff([f["t"] for f in frames])
    assert np.allclose(gaps, 1 / 30, atol=0.002), "a frame was skipped or doubled"
    assert len(index["sheets"]) == 4  # 16 per sheet
    for name in index["sheets"]:
        sheet = cv2.imread(str(tmp_path / name))
        assert max(sheet.shape[:2]) <= SHEET_MAX_PX
    full = [cv2.imread(str(tmp_path / f["file"])) for f in frames]
    assert all(img.shape[:2] == (1080, 1920) for img in full)
    # testsrc2 changes every frame, so no two neighbours may be identical.
    assert all(np.any(a != b) for a, b in zip(full, full[1:]))


def test_offset_maps_to_original_time(clip_30fps):
    # The clip is a window that starts at 100 s in the original.
    times = [t for t, _ in iter_frames(clip_30fps, start=102.0, end=102.5, offset=100.0)]
    assert times[0] == pytest.approx(102.0, abs=0.001) and len(times) == 15


def test_overview_at_1_fps(clip_30fps, tmp_path):
    index = contact_sheets(clip_30fps, tmp_path, fps=1)
    assert len(index["frames"]) == 10 and len(index["sheets"]) == 1


def test_portrait_sheet_fits(tmp_path):
    path = tmp_path / "portrait.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=1",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    index = contact_sheets(path, tmp_path / "out")
    assert len(index["frames"]) == 30
    sheet = cv2.imread(str(tmp_path / "out" / index["sheets"][0]))
    assert max(sheet.shape[:2]) <= SHEET_MAX_PX


def test_scene_cuts(tmp_path):
    path = tmp_path / "cuts.mp4"
    parts = [f"color=c={c}:size=640x360:rate=30:duration=2" for c in ("red", "blue", "green")]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", parts[0], "-f", "lavfi", "-i", parts[1],
                    "-f", "lavfi", "-i", parts[2], "-filter_complex", "[0][1][2]concat=n=3:v=1",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    scenes = scene_cuts(path, offset=10.0)
    assert [s["start"] for s in scenes] == pytest.approx([10.0, 12.0, 14.0], abs=0.05)
