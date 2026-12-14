"""Background setup on a fresh machine (a Claude Code cloud session): the full package and ffmpeg.

The MCP server starts before this finishes; tools wait on READY.
"""

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

READY = threading.Event()
READY.set()  # Normal case: nothing to install.
STATUS = {"state": "ready", "steps": []}
REPO = Path(__file__).resolve().parents[1]
WAIT_S = 900


def in_cloud() -> bool:
    return os.environ.get("CLAUDE_CODE_REMOTE", "").lower() == "true"


def start_setup():
    READY.clear()
    STATUS["state"] = "installing"
    threading.Thread(target=_setup, daemon=True, name="video-bridge-setup").start()


def wait_ready():
    if not READY.wait(WAIT_S):
        raise RuntimeError("Video Bridge is still installing its packages; try again in a minute.")
    if STATUS["state"] == "failed":
        raise RuntimeError("Video Bridge setup failed: " + "; ".join(STATUS["steps"][-3:]))


def _setup():
    try:
        _step("packages", [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
                           "-e", str(REPO), "deno"])
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            apt = shutil.which("apt-get")
            if apt and hasattr(os, "geteuid") and os.geteuid() == 0:
                _step("apt update", [apt, "update", "-qq"], must=False)
                _step("ffmpeg", [apt, "install", "-y", "-qq", "ffmpeg"], must=False)
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            # No apt: a static build from PyPI.
            _step("static-ffmpeg", [sys.executable, "-m", "pip", "install", "-q", "static-ffmpeg"])
            import static_ffmpeg.run as sf  # noqa: PLC0415 - installed just above
            ffmpeg, _ = sf.get_or_fetch_platform_executables_else_raise()
            os.environ["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + os.environ["PATH"]
            STATUS["steps"].append("static-ffmpeg: ok")
        STATUS["state"] = "ready"
    except Exception as e:  # noqa: BLE001 - reported by the tools and doctor()
        STATUS["state"] = "failed"
        STATUS["steps"].append(f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        READY.set()


def _step(name, cmd, must=True):
    p = subprocess.run(cmd, capture_output=True, text=True)
    STATUS["steps"].append(f"{name}: {'ok' if p.returncode == 0 else 'failed'}")
    if p.returncode != 0 and must:
        raise RuntimeError(f"{name} failed: {(p.stderr or p.stdout).strip()[-300:]}")
