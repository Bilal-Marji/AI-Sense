"""faster-whisper timestamped speech."""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# "small" on CPU, greedy decoding: about 6x real time on a 12-thread laptop CPU (a 5 minute window
# in ~50 s, a 12 minute talk in ~2 min). Beam search 5 was twice as slow with the same words.
# Override with VIDEO_BRIDGE_WHISPER_MODEL (e.g. "base" for speed, "large-v3-turbo" with a GPU).
DEFAULT_MODEL_CPU = "small"
DEFAULT_MODEL_GPU = "large-v3-turbo"
SR = 16000

# A spoken instruction in a tutorial ("click the add menu", "set the power to 500"): the action usually
# happens on screen right then, so the close-up pass looks at it frame by frame.
STEP_VERBS = (
    "click", "press", "hit", "hold", "select", "choose", "pick", "set", "change", "turn", "switch", "toggle",
    "enable", "disable", "drag", "drop", "add", "open", "close", "type", "enter", "move", "rotate", "scale",
    "apply", "save", "export", "render", "adjust", "increase", "decrease", "lower", "raise", "go to",
    "right-click", "double-click", "duplicate", "delete", "cut", "paste", "keyframe", "mask",
)
_STEP = re.compile(r"\b(" + "|".join(re.escape(v) for v in STEP_VERBS) + r")\b", re.IGNORECASE)

def cuda_dll_dirs(roots: list[str] | None = None) -> list[Path]:
    """The bin folders of the nvidia-cublas-cu12 / nvidia-cudnn-cu12 pip packages, if installed."""
    if roots is None:
        spec = importlib.util.find_spec("nvidia")
        roots = list(spec.submodule_search_locations or []) if spec else []
    return sorted(p for r in roots for p in Path(r).glob("*/bin") if p.is_dir())


def add_cuda_dlls() -> list[Path]:
    """On Windows, put the pip packages' cuBLAS and cuDNN folders on PATH, before faster_whisper loads.

    ctranslate2 loads cublas64_12.dll by name at first use, which searches PATH: without this a GPU run fails
    with "Library cublas64_12.dll is not found". os.add_dll_directory alone does not fix it (checked on an
    RTX 4070, ctranslate2 4.9.3)."""
    if sys.platform != "win32":
        return []
    path = os.environ.get("PATH", "").split(os.pathsep)
    dirs = [d for d in cuda_dll_dirs() if str(d) not in path]
    if dirs:
        os.environ["PATH"] = os.pathsep.join([str(d) for d in dirs] + path)
    return dirs


def transcribe(media: Path, offset: float = 0.0, model: str | None = None) -> dict:
    """Speech with segment and word times (original-video seconds), plus the spoken steps."""
    add_cuda_dlls()
    from faster_whisper import WhisperModel
    import ctranslate2
    from video_bridge.local.beats import load_audio
    import librosa

    gpu = ctranslate2.get_cuda_device_count() > 0
    name = model or os.environ.get("VIDEO_BRIDGE_WHISPER_MODEL") or (DEFAULT_MODEL_GPU if gpu else DEFAULT_MODEL_CPU)
    opts = dict(device="cuda" if gpu else "cpu", compute_type="float16" if gpu else "int8")
    try:
        # Use the copy on disk without asking huggingface.co for a newer one: local-only runs stay offline.
        w = WhisperModel(name, local_files_only=True, **opts)
    except Exception:
        w = WhisperModel(name, **opts)  # first use: download the model (public weights; nothing is sent)
    y = load_audio(media)
    y = librosa.resample(y, orig_sr=22050, target_sr=SR)
    # vad_filter skips music and silence, which is both faster and stops Whisper inventing words there.
    segs, info = w.transcribe(y, word_timestamps=True, vad_filter=True, beam_size=1)
    segments = []
    for s in segs:
        words = [{"t": round(x.start + offset, 2), "t_end": round(x.end + offset, 2), "w": x.word.strip()}
                 for x in (s.words or [])]
        segments.append({"t": round(s.start + offset, 2), "t_end": round(s.end + offset, 2),
                         "text": s.text.strip(), "words": words})
    return {"model": name, "language": info.language, "segments": segments, "steps": steps(segments)}


def steps(segments: list[dict]) -> list[dict]:
    """Lines that give an instruction, timed to the instruction word."""
    found = []
    for s in segments:
        m = _STEP.search(s["text"])
        if not m:
            continue
        verb = m.group(1).lower().split()[0]
        t = next((w["t"] for w in s["words"] if w["w"].lower().strip(".,!?").startswith(verb)), s["t"])
        found.append({"t": t, "text": s["text"]})
    return found


def write_transcript(media: Path, out_dir: Path, offset: float = 0.0) -> dict:
    data = transcribe(media, offset)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "transcript.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return data
