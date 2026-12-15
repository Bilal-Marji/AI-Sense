import subprocess

import numpy as np
import pytest

from video_bridge.local.motion import motion_curve, spikes, track

FPS, W, H = 30, 1280, 720


@pytest.fixture(scope="module")
def fast_move(tmp_path_factory):
    """10 s: a square sits still, darts across the frame at 4.0-4.3 s, sits still, then a hard cut at 8 s."""
    rng = np.random.default_rng(1)
    bg = cv2_blur(rng.integers(0, 255, (H, W, 3), dtype=np.uint8))
    bg2 = cv2_blur(rng.integers(0, 255, (H, W, 3), dtype=np.uint8))
    path = tmp_path_factory.mktemp("motion") / "fast_move.mp4"
    proc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", str(path)],
                            stdin=subprocess.PIPE)
    for i in range(FPS * 10):
        t = i / FPS
        frame = (bg if t < 8 else bg2).copy()
        x = 150 if t < 4 else (1000 if t >= 4.3 else 150 + (t - 4) / 0.3 * 850)
        frame[300:400, int(x):int(x) + 100] = (255, 255, 255)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    proc.wait()
    return path


def cv2_blur(img):
    """Soft, high-contrast blobs, so the texture survives downscaling like a real scene."""
    import cv2
    img = cv2.GaussianBlur(img, (0, 0), 12).astype(np.float32)
    return cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def test_s5_spike_at_the_fast_move(fast_move):
    """S5: one obvious fast move gives a motion spike at that moment, and nowhere else."""
    curve = motion_curve(fast_move)
    found = spikes(curve)
    assert len(found) == 1, found
    s = found[0]
    assert 4.0 <= s["t"] <= 4.35 and s["kind"] == "object" and s["major"]
    assert s["start"] >= 3.95 and s["end"] <= 4.4
    # The cut at 8 s is reported as a cut, not as motion.
    assert [p["t"] for p in curve if p.get("cut")] == pytest.approx([8.0], abs=0.04)


def test_track_follows_the_square(fast_move):
    rows = track(fast_move, 3.9, 4.4)
    moving = [r for r in rows if "region" in r and 4.0 < r["t"] <= 4.3]
    assert len(moving) >= 7
    xs = [r["region"]["center_px"][0] for r in moving]
    assert xs == sorted(xs), "centre should move steadily right"
    step = 850 / 0.3 / FPS  # about 94 px a frame
    assert np.median([r["region"]["move_px"][0] for r in moving]) == pytest.approx(step, rel=0.25)
    assert all(abs(r["camera_px"][0]) < 2 for r in rows[1:])  # the camera doesn't move


def test_back_to_back_cut_frames_are_one_event():
    """E3: a blur whip marked every frame as a cut (59 'cuts' for 9 shots)."""
    from video_bridge.local.motion import cut_runs
    runs = cut_runs([1.0, 3.63, 3.67, 3.7, 3.73, 3.77, 3.8, 3.83, 4.0, 4.03, 7.77, 7.8])
    assert [r["start"] for r in runs] == [1.0, 3.63, 4.0, 7.77]
    assert runs[1] == {"start": 3.63, "end": 3.83, "frames": 7}
