"""librosa onsets, beats, RMS loudness."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import librosa
import numpy as np

SR = 22050
BEAT_HOP = 256   # 11.6 ms
ONSET_HOP = 128  # 5.8 ms, so onset times land within a few ms
LOUDNESS_STEP_S = 0.1


def load_audio(path: Path) -> np.ndarray:
    """Mono audio at SR from any video or audio file (ffmpeg decodes it)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg isn't installed. Install it with: winget install ffmpeg")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp, "audio.wav")
        proc = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), str(wav)],
                              capture_output=True, text=True)
        if proc.returncode != 0 or not wav.exists():
            raise RuntimeError(f"No audio could be read from {path}: {proc.stderr.strip()[-300:]}")
        y, _ = librosa.load(wav, sr=SR, mono=True)
    return y


def beats(y: np.ndarray, offset: float = 0.0, onset_list: list[dict] | None = None) -> dict:
    """Beat grid. Beats are snapped to nearby onsets, which are timed more finely."""
    onset_list = onsets(y) if onset_list is None else onset_list
    _, frames = librosa.beat.beat_track(y=y, sr=SR, hop_length=BEAT_HOP, bpm=bar_tempo(y))
    times = librosa.frames_to_time(frames, sr=SR, hop_length=BEAT_HOP)
    on_t = np.array([o["t"] for o in onset_list])
    times = np.array([_snap(t, on_t) for t in times])

    # librosa often locks onto half the real tempo (174 BPM read as 87). If the points halfway
    # between beats hit about as hard as the beats, the real grid is twice as fast. Only the
    # band below 1.5 kHz counts, so offbeat hi-hats don't fake a double-time grid.
    # On test loops the ratio was 0.18 to 0.29 at the true tempo and 0.68 at half of it.
    doubled = False
    if len(times) > 3:
        low = _low_band_flux(y)
        mids = (times[:-1] + times[1:]) / 2
        if _flux_near(mids, low) >= 0.5 * _flux_near(times, low) and _bpm(times) * 2 <= 200:
            times = np.sort(np.concatenate([times, [_snap(t, on_t) for t in mids]]))
            doubled = True

    bpm = _bpm(times)
    gaps_ms = np.diff(times) * 1000
    return {
        "bpm": bpm,
        # The tempo at the other octave, in case the music is felt in half or double time.
        "alt_bpm": (round(bpm / 2, 2) if doubled or bpm * 2 > 200 else round(bpm * 2, 2)) if bpm else None,
        "doubled": doubled,
        "beat_gap_ms": {"median": _r(np.median(gaps_ms)), "min": _r(gaps_ms.min()), "max": _r(gaps_ms.max())}
        if len(gaps_ms) else None,
        "beats": [round(float(t) + offset, 3) for t in times],
    }


# Tempos the beat period is looked for in. The half-time check in beats() can double the result.
TEMPO_RANGE = (60.0, 200.0)


def bar_tempo(y: np.ndarray) -> float | None:
    """The tempo whose beat period also repeats at 2 and 4 beats (half a bar, a bar).

    librosa's own estimate picks the single strongest repeat, nudged towards 120 BPM. With hi-hats on every 16th
    (trap), the hits repeat about equally every 3, 4 and 5 sixteenths, and it picked 5 sixteenths: 140 BPM read as
    112, and 150 as 119.5, with uneven beat gaps (synthetic trap loops, 2026-12-15). Only the real beat also lines
    up with the bar, where the clap and kick pattern repeats. Returns None (librosa decides) if there's no pulse.
    """
    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=ONSET_HOP)
    ac = librosa.autocorrelate(env - env.mean())
    if len(ac) < 2 or ac[0] <= 0:
        return None
    ac = ac / ac[0]
    frames_per_min = SR / ONSET_HOP * 60
    bpms = np.arange(*TEMPO_RANGE, 0.1)
    lags = np.arange(len(ac))
    score = sum(np.interp(m * frames_per_min / bpms, lags, ac, right=0.0) for m in (1, 2, 4))
    return float(bpms[np.argmax(score)]) if score.max() > 0 else None


# Spectral flux (log-mel, so roughly independent of volume) measured on test sounds: steady tones and
# noise peak at 0.1-1.3, real music at 3-7.5 with most hits around 1. Below MIN_ONSET_FLUX it's not a
# hit; strength is scaled against at least STRENGTH_REF so a clip with no real hits has no strong ones.
MIN_ONSET_FLUX = 0.4
STRENGTH_REF = 2.0


def onsets(y: np.ndarray, offset: float = 0.0) -> list[dict]:
    """Every onset with its strength, 0 to 1 (1 = the biggest hit in the clip)."""
    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=ONSET_HOP)
    # Backtracking moves each onset from the flux peak back to where the hit starts. Without it
    # times land about 9 ms late; with it, about 3 ms early (measured on test drum loops).
    frames = librosa.onset.onset_detect(onset_envelope=env, sr=SR, hop_length=ONSET_HOP, backtrack=True)
    times = librosa.frames_to_time(frames, sr=SR, hop_length=ONSET_HOP)
    peaks = np.array([env[f:f + 8].max() for f in frames]) if len(frames) else np.array([])
    top = max(float(peaks.max()) if len(peaks) else 0.0, STRENGTH_REF)
    return [{"t": round(float(t) + offset, 3), "strength": round(float(p) / top, 3)}
            for t, p in zip(times, peaks) if p >= MIN_ONSET_FLUX]


def loudness(y: np.ndarray, offset: float = 0.0) -> list[dict]:
    """RMS level in dBFS every LOUDNESS_STEP_S seconds."""
    hop = int(SR * LOUDNESS_STEP_S)
    rms = librosa.feature.rms(y=y, frame_length=hop * 2, hop_length=hop, center=True)[0]
    db = librosa.amplitude_to_db(rms, ref=1.0, top_db=None)
    return [{"t": round(i * LOUDNESS_STEP_S + offset, 2), "db": round(max(float(v), -90.0), 1)} for i, v in enumerate(db)]


def measure(path: Path, out_dir: Path, offset: float = 0.0) -> dict:
    """Write beats.json (beats + onsets) and loudness.json; return a short summary."""
    y = load_audio(path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    hits = onsets(y)
    b = beats(y, offset, hits)
    b["onsets"] = [{"t": round(o["t"] + offset, 3), "strength": o["strength"]} for o in hits]
    level = loudness(y, offset)
    (out_dir / "beats.json").write_text(json.dumps(b, indent=1))
    (out_dir / "loudness.json").write_text(json.dumps(level, indent=1))
    loudest = max(level, key=lambda p: p["db"]) if level else None
    return {
        "duration_s": round(len(y) / SR, 2),
        "bpm": b["bpm"],
        "alt_bpm": b["alt_bpm"],
        "beats": len(b["beats"]),
        "onsets": len(b["onsets"]),
        "big_onsets": [o["t"] for o in b["onsets"] if o["strength"] >= 0.6],
        "loudest": loudest,
        "files": ["beats.json", "loudness.json"],
    }


def _snap(t, onset_times, within=0.035):
    if not len(onset_times):
        return float(t)
    i = int(np.argmin(np.abs(onset_times - t)))
    return float(onset_times[i]) if abs(onset_times[i] - t) <= within else float(t)


def _low_band_flux(y, max_hz=1500):
    mel = librosa.feature.melspectrogram(y=y, sr=SR, hop_length=ONSET_HOP, n_mels=128, fmax=8000)
    keep = librosa.mel_frequencies(n_mels=128, fmax=8000) < max_hz
    return librosa.onset.onset_strength(S=librosa.power_to_db(mel[keep]), sr=SR, hop_length=ONSET_HOP)


def _flux_near(points, flux):
    """Mean of the strongest flux from 23 ms before to 35 ms after each point."""
    frames = (np.asarray(points) * SR / ONSET_HOP).astype(int)
    return float(np.mean([flux[max(0, f - 4):f + 6].max(initial=0.0) for f in frames]))


def _bpm(times):
    """Least-squares slope of beat time against beat number; steadier than averaging gaps."""
    if len(times) < 2:
        return None
    slope = np.polyfit(np.arange(len(times)), times, 1)[0]
    return round(60 / float(slope), 2)


def _r(x):
    return round(float(x), 1)
