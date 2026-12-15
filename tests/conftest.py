import os
import shutil
import subprocess
import tempfile

import pytest

live = pytest.mark.skipif(os.environ.get("VB_LIVE") != "1", reason="network test; set VB_LIVE=1")


@pytest.fixture(scope="session", autouse=True)
def _own_temp_dir(tmp_path_factory):
    """Analysis folders the tests make go in pytest's own temp area (which pytest prunes), not the user's temp folder,
    where they used to pile up at about 100 MB a run."""
    old = tempfile.tempdir
    own = str(tmp_path_factory.mktemp("tempdir"))
    tempfile.tempdir = own
    # Servers the tests start in another process use it too (and their cleaner sweeps it, not the user's).
    old_env = {k: os.environ.get(k) for k in ("TMP", "TEMP", "TMPDIR")}
    os.environ.update(TMP=own, TEMP=own, TMPDIR=own)
    yield
    tempfile.tempdir = old
    for k, v in old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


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
