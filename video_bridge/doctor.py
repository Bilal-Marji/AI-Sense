"""Setup checks + test call."""

import shutil
import subprocess
import sys

STEPS = {
    "python": "Install Python 3.10 or newer from python.org.",
    "ffmpeg": "Install ffmpeg: winget install ffmpeg (then restart Claude so it sees it).",
    "yt_dlp": "Install the project's packages: pip install -e . (in the video-bridge folder).",
    "deno": "Optional but recommended for YouTube: winget install DenoLand.Deno",
    "gemini_key": ("Get a free key at https://aistudio.google.com/apikey and paste it into the .env file in the "
                   "video-bridge folder as GEMINI_API_KEY=... Paste it there yourself, not into the chat. "
                   "Without a key everything still works in local-only mode, minus the descriptions of sound and picture."),
}


def run(test_call: bool = True) -> dict:
    checks = {
        "python": {"ok": sys.version_info >= (3, 10), "found": sys.version.split()[0]},
        "ffmpeg": _tool("ffmpeg"),
        "ffprobe": _tool("ffprobe"),
        "yt_dlp": _module("yt_dlp"),
        "deno": _tool("deno"),
    }
    from video_bridge.gemini.client import api_key
    key = api_key()
    checks["gemini_key"] = {"ok": bool(key)}
    if key and test_call:
        checks["gemini_test_call"] = _test_call()
    todo = [STEPS[k] for k, v in checks.items() if not v["ok"] and k in STEPS]
    if "gemini_test_call" in checks and not checks["gemini_test_call"]["ok"]:
        todo.append("The Gemini key is there but the test call failed: check the key in .env, or try again later "
                    "if the error says the model is busy or out of quota.")
    essentials = ("python", "ffmpeg", "ffprobe", "yt_dlp")
    return {"ready": all(checks[k]["ok"] for k in essentials),
            "mode": "full" if checks["gemini_key"]["ok"] else "local-only (no Gemini key)",
            "checks": checks, "todo": todo}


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
