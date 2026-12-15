"""Setup checks + test call."""

import importlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

# import name -> pip name, for everything the PC side needs.
PACKAGES = {
    "yt_dlp": "yt-dlp", "librosa": "librosa", "cv2": "opencv-python", "scenedetect": "scenedetect",
    "faster_whisper": "faster-whisper", "google.genai": "google-genai", "dotenv": "python-dotenv",
    "mcp": "mcp", "soundfile": "soundfile", "scipy": "scipy",
}

STEPS = {
    "python": "Install Python 3.10 or newer from python.org.",
    "ffmpeg": "Install ffmpeg: winget install ffmpeg (then restart Claude so it sees it).",
    "yt_dlp": "Install the project's packages: pip install -e . (in the video-bridge folder).",
    "deno": "Optional but recommended for YouTube: winget install DenoLand.Deno",
    "gemini_key": ("Get a free key at https://aistudio.google.com/apikey and paste it into the .env file in the "
                   "video-bridge folder as GEMINI_API_KEY=... Paste it there yourself, not into the chat. "
                   "Without a key everything still works in local-only mode, minus the descriptions of sound and picture."),
}


def run(test_call: bool = True, install: bool = True) -> dict:
    checks = {
        "python": {"ok": sys.version_info >= (3, 10), "found": sys.version.split()[0]},
        "python_packages": _packages(install),
        "ffmpeg": _tool("ffmpeg"),
        "ffprobe": _tool("ffprobe"),
        "yt_dlp": _module("yt_dlp"),
        "deno": _tool("deno"),
    }
    from video_bridge import cloud
    from video_bridge.gemini.client import ENV_FILE, api_key
    key = api_key()
    # Only make a .env for someone who has to paste a key into it: not when the key is already set, and not in
    # a cloud session (the key comes from the environment settings there).
    env_made = not key and not cloud.in_cloud() and _env_file(ENV_FILE)
    checks["gemini_key"] = {"ok": bool(key), "env_file": str(ENV_FILE)}
    if env_made:
        checks["gemini_key"]["note"] = "Created .env from .env.example; the key goes after GEMINI_API_KEY="
    if key and test_call:
        checks["gemini_test_call"] = _test_call()
    steps = dict(STEPS)
    if cloud.in_cloud():
        steps["gemini_key"] = ("This is a Claude Code cloud session: add GEMINI_API_KEY as an environment variable in "
                               "the cloud environment's settings (claude.ai/code), then start a new session. Don't paste "
                               "the key into the chat. Free keys: https://aistudio.google.com/apikey")
    todo = [steps[k] for k, v in checks.items() if not v["ok"] and k in steps]
    if "gemini_test_call" in checks and not checks["gemini_test_call"]["ok"]:
        todo.append("The Gemini key is there but the test call failed: check the key in .env, or try again later "
                    "if the error says the model is busy or out of quota.")
    if not checks["python_packages"]["ok"]:
        todo.append("Some Python packages couldn't be installed: " + ", ".join(checks["python_packages"]["missing"])
                    + f". In the video-bridge folder run: {sys.executable} -m pip install -e .")
    from video_bridge import queue
    essentials = ("python", "python_packages", "ffmpeg", "ffprobe", "yt_dlp")
    return {"ready": all(checks[k]["ok"] for k in essentials), "cloud_session": cloud.in_cloud(),
            "mode": "full" if checks["gemini_key"]["ok"] else "local-only (no Gemini key)",
            "checks": checks, "todo": todo,
            "queue": {"file": str(queue.QUEUE_FILE), "waiting": len(queue.pending())}}


def _packages(install: bool) -> dict:
    missing = [m for m in PACKAGES if not _importable(m)]
    installed = []
    if missing and install:
        pip = [PACKAGES[m] for m in missing]
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", *pip], capture_output=True, text=True)
        importlib.invalidate_caches()
        installed = [m for m in missing if _importable(m)]
        missing = [m for m in missing if m not in installed]
    return {"ok": not missing, "missing": [PACKAGES[m] for m in missing], "installed_now": [PACKAGES[m] for m in installed]}


def _importable(name) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _env_file(env: Path) -> bool:
    """Make .env from .env.example so the user only has to paste the key. Returns True if created."""
    example = env.with_name(".env.example")
    if env.exists() or not example.exists():
        return False
    env.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    return True


def _tool(name):
    path = shutil.which(name)
    if not path:
        return {"ok": False}
    out = subprocess.run([path, "-version" if name.startswith("ff") else "--version"], capture_output=True, text=True)
    return {"ok": True, "found": (out.stdout or out.stderr).splitlines()[0][:80] if (out.stdout or out.stderr) else path}


def _module(name):
    try:
        mod = __import__(name)
        version = getattr(getattr(mod, "version", None), "__version__", None) or getattr(mod, "__version__", "")
        return {"ok": True, "found": version}
    except ImportError:
        return {"ok": False}


def _test_call():
    from google.genai import types
    from video_bridge.gemini.client import Gemini
    try:
        g = Gemini(models=["gemini-3.5-flash-lite"])  # the cheapest model, 500 free requests a day
        r = g.generate(types.Part(text="(no video: this is a setup test)"), "Reply with one cue that says OK.")
        return {"ok": True, "model": r.model, "seconds": r.seconds}
    except Exception as e:  # noqa: BLE001 - report any failure to the user
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}


def main():
    """`video-bridge-doctor`: the same checks from a terminal."""
    import logging
    from video_bridge.mcp_server import _tools_on_path
    for noisy in ("httpx", "google_genai", "google_genai.models"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _tools_on_path()
    r = run()
    for name, c in r["checks"].items():
        print(f"{'ok ' if c['ok'] else 'NO '} {name}  {c.get('found') or c.get('model') or c.get('error') or ''}")
    print(f"\nMode: {r['mode']}")
    for step in r["todo"]:
        print(f"- {step}")
    print("\nReady." if r["ready"] else "\nNot ready yet: see the steps above.")


if __name__ == "__main__":
    main()
