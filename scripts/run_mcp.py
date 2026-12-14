"""Start the video-bridge MCP server from this repo (what .mcp.json runs).

On a PC with the repo's .venv it just runs the server there. In a fresh machine, such as a Claude Code
cloud session, it makes the .venv, installs the few packages the server needs to start, and starts it
at once; the heavy packages and ffmpeg install in the background (video_bridge/cloud.py) while the
tools wait for them. Nothing here may print to stdout: that's the MCP channel.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VENV_PY = REPO / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
QUICK = ["mcp", "python-dotenv"]


def _quiet(cmd):
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=sys.stderr).returncode == 0


def main():
    env = dict(os.environ)
    if not VENV_PY.exists():
        if not _quiet([sys.executable, "-m", "venv", str(REPO / ".venv")]):
            sys.exit("video-bridge: couldn't create .venv (on Debian/Ubuntu: apt-get install python3-venv)")
        env["VIDEO_BRIDGE_BOOTSTRAP"] = "1"
    probe = subprocess.run([str(VENV_PY), "-c", "import mcp, dotenv, video_bridge"], capture_output=True)
    if probe.returncode != 0:
        _quiet([str(VENV_PY), "-m", "pip", "install", "-q", "--disable-pip-version-check", *QUICK])
        env["VIDEO_BRIDGE_BOOTSTRAP"] = "1"
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    # stdin/stdout are passed straight through to the server.
    sys.exit(subprocess.call([str(VENV_PY), "-m", "video_bridge.mcp_server"], env=env, cwd=str(REPO)))


if __name__ == "__main__":
    main()
