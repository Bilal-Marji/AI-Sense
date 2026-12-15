"""S11: transcript on a 2 minute tutorial clip with speech at known times (Windows text-to-speech)."""

import json
import re
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from video_bridge.local import transcript
from video_bridge.local.transcript import steps
from video_bridge.pipeline import analyze

LINES = [
    "Welcome to this quick tutorial on lighting a simple scene.",
    "First, click the add menu and choose an area light.",
    "Now set the power to five hundred watts.",
    "Next, rotate the light so it points at the cube.",
    "Press F twelve to render the image.",
    "Finally, change the color temperature to warm white and save the file.",
]
STARTS = [3, 20, 40, 60, 80, 100]


def test_steps_are_timed_to_the_instruction_word():
    segs = [{"t": 10.0, "text": "Now set the power to 500 watts.", "words": [{"t": 10.0, "w": "Now"}, {"t": 10.4, "w": "set"}]},
            {"t": 20.0, "text": "Welcome to this tutorial.", "words": []}]
    assert steps(segs) == [{"t": 10.4, "text": "Now set the power to 500 watts."}]


def test_cuda_dll_dirs_finds_the_pip_package_bin_folders(tmp_path):
    for pkg in ("cublas", "cudnn"):
        (tmp_path / "nvidia" / pkg / "bin").mkdir(parents=True)
    (tmp_path / "nvidia" / "cuda_runtime").mkdir()  # no bin folder: ignored
    found = transcript.cuda_dll_dirs([str(tmp_path / "nvidia")])
    assert found == [tmp_path / "nvidia" / "cublas" / "bin", tmp_path / "nvidia" / "cudnn" / "bin"]
    assert transcript.cuda_dll_dirs([]) == []


def test_add_cuda_dlls_puts_them_on_path_once(tmp_path, monkeypatch):
    bins = [tmp_path / "nvidia" / p / "bin" for p in ("cublas", "cudnn")]
    for b in bins:
        b.mkdir(parents=True)
    monkeypatch.setattr(transcript, "cuda_dll_dirs", lambda: bins)
    monkeypatch.setattr(transcript.sys, "platform", "win32")
    monkeypatch.setenv("PATH", "C:\\existing")
    assert transcript.add_cuda_dlls() == bins
    path = transcript.os.environ["PATH"].split(transcript.os.pathsep)
    assert path == [str(b) for b in bins] + ["C:\\existing"]
    assert transcript.add_cuda_dlls() == []  # already there: PATH is not grown again
    monkeypatch.setattr(transcript.sys, "platform", "linux")
    monkeypatch.setenv("PATH", "/usr/bin")
    assert transcript.add_cuda_dlls() == [] and transcript.os.environ["PATH"] == "/usr/bin"


@pytest.fixture(scope="module")
def tutorial(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("uses Windows text-to-speech to make speech at known times")
    d = tmp_path_factory.mktemp("tts")
    script = "Add-Type -AssemblyName System.Speech;" + "".join(
        f"$x=New-Object System.Speech.Synthesis.SpeechSynthesizer;$x.SetOutputToWaveFile('{d}\\line{i}.wav');"
        f"$x.Speak('{line}');$x.Dispose();" for i, line in enumerate(LINES))
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
    truth, inputs, filt = [], [], []
    for i, st in enumerate(STARTS):
        y, sr = sf.read(d / f"line{i}.wav")
        voiced = np.flatnonzero(np.abs(y) > 0.02)
        truth.append(st + voiced[0] / sr)
        inputs += ["-i", str(d / f"line{i}.wav")]
        filt.append(f"[{i}:a]adelay={st * 1000}:all=1,aresample=44100[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(len(LINES))) + f"amix=inputs={len(LINES)}:normalize=0,apad=whole_dur=120[aout]"
    clip = d / "tutorial.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *inputs, "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=30:duration=120", "-filter_complex", ";".join(filt) + ";" + mix,
                    "-map", f"{len(LINES)}:v", "-map", "[aout]", "-t", "120", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(clip)], check=True)
    return clip, truth


def _norm(text):
    text = text.lower().replace("500", "five hundred").replace("f12", "f twelve")
    return re.sub(r"[^a-z ]", "", text).split()


def test_s11_transcript(tutorial, tmp_path):
    clip, truth = tutorial
    res = analyze(str(clip), "how is the light set up", local=True, out_dir=tmp_path)
    assert res["status"] == "ok" and not res["warnings"], res
    data = json.loads((tmp_path / "transcript.json").read_text(encoding="utf-8"))
    segs = data["segments"]
    print(json.dumps([(s["t"], s["text"]) for s in segs], indent=1))

    # The words are right.
    assert _norm(" ".join(s["text"] for s in segs)) == _norm(" ".join(LINES))
    # Each line starts within 0.5 s of when it's really spoken.
    assert len(segs) == len(LINES)
    for s, t in zip(segs, truth):
        assert abs(s["t"] - t) <= 0.5, (s, t)
    # Spoken steps become close-up windows.
    close = json.loads((tmp_path / "closeups.json").read_text())
    spoken = [w for w in close["windows"] if "spoken step" in w["why"]]
    assert spoken and any(w["start"] <= 40.6 <= w["end"] for w in spoken), close["windows"]
    assert "transcript.json" in (tmp_path / "MANIFEST.md").read_text(encoding="utf-8")


def test_whisper_loads_from_disk_without_asking_online(monkeypatch, tmp_path):
    """S12: a private run must not contact huggingface.co when the model is already downloaded."""
    import faster_whisper
    from video_bridge.local import transcript
    calls = []

    class Stop(Exception):
        pass

    class FakeModel:
        def __init__(self, name, **kw):
            calls.append(kw.get("local_files_only", False))
            raise Stop

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    with pytest.raises(Stop):
        transcript.transcribe(tmp_path / "none.wav", model="small")
    assert calls[0] is True, "the first try must be offline"
