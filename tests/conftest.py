import os
import shutil
import subprocess

import pytest

live = pytest.mark.skipif(os.environ.get("VB_LIVE") != "1", reason="network test; set VB_LIVE=1")


@pytest.fixture(scope="session")
def clip_30fps(tmp_path_factory):
    """A 10 s, 30 fps, 1080p test clip with a tone and a frame counter."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    path = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=10",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=10", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path
