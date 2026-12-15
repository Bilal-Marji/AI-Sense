import subprocess
import wave

import numpy as np
import pytest

from conftest import live

from video_bridge.local.beats import SR, beats, load_audio, loudness, measure, onsets

RNG = np.random.default_rng(0)


def _hit(kind, n, rng=RNG):
    t = np.arange(n) / SR
    if kind == "kick":
        return np.sin(2 * np.pi * (50 + 70 * np.exp(-t * 30)) * t) * np.exp(-t * 18)
    if kind == "snare":
        return rng.normal(0, 0.5, n) * np.exp(-t * 25) + 0.3 * np.sin(2 * np.pi * 190 * t) * np.exp(-t * 30)
    return np.diff(rng.normal(0, 0.25, n + 1)) * np.exp(-t * 80)  # hat


def drum_loop(bpm, seconds=30):
    """Kick on every beat, snare on 2 and 4, hats on eighths, a bass note per bar."""
    y = np.zeros(int(seconds * SR))
    beat = 60 / bpm
    n = int(0.3 * SR)
    for i in range(int(seconds / beat * 2)):
        start = int(i * beat / 2 * SR)
        if start + n > len(y):
            break
        y[start:start + n] += 0.25 * _hit("hat", n)
        if i % 2 == 0:
            y[start:start + n] += 0.8 * _hit("kick" if (i // 2) % 2 == 0 else "snare", n)
        if i % 8 == 0:
            m = min(int(beat * 4 * SR), len(y) - start)
            t = np.arange(m) / SR
            y[start:start + m] += 0.2 * np.sin(2 * np.pi * [55, 65.4, 49, 73.4][(i // 8) % 4] * t)
    return np.clip(y, -1, 1)


def trap_loop(bpm, seconds=40):
    """Trap: kick + 808 on 1 and the 'and' of 3, clap on 3 only (half-time), open hat on the 'and' of 2,
    hi-hats on every 16th with a triplet roll over the last beat of every other bar."""
    y = np.zeros(int(seconds * SR))
    step = 60 / bpm / 4  # a 16th note
    rng = np.random.default_rng(bpm)  # its own noise, so other tests' random draws don't depend on test order
    t808 = np.arange(int(1.2 * SR)) / SR
    t_clap = np.arange(int(0.3 * SR)) / SR

    def add(at, sig, gain):
        i = int(at * SR)
        m = min(len(sig), len(y) - i)
        if m > 0:
            y[i:i + m] += gain * sig[:m]

    for b in range(int(seconds / (16 * step))):
        t0 = b * 16 * step
        for k in (0, 10):
            add(t0 + k * step, _hit("kick", int(0.25 * SR), rng), 0.9)
            add(t0 + k * step, np.tanh(2.5 * np.sin(2 * np.pi * [43.65, 51.9][b % 2] * t808)) * np.exp(-t808 * 2.2), 0.6)
        add(t0 + 8 * step, _hit("snare", len(t_clap), rng) * 0.6 + 0.4 * np.sin(2 * np.pi * 200 * t_clap) * np.exp(-t_clap * 30), 0.9)
        add(t0 + 6 * step, _hit("hat", int(0.25 * SR), rng) * np.exp(-np.arange(int(0.25 * SR)) / SR * 8), 0.6)
        roll = b % 2 == 1
        for s in range(12 if roll else 16):
            add(t0 + s * step, _hit("hat", int(0.06 * SR), rng), 1.0)
        if roll:
            for r in range(6):
                add(t0 + 12 * step + r * (4 * step / 6), _hit("hat", int(0.04 * SR), rng), 0.6 + r * 0.08)
    return np.clip(0.8 * y, -1, 1)


@pytest.mark.parametrize("bpm", [140, 150, 155, 160])
def test_trap_tempo_and_grid(bpm):
    """16th hats make every multiple of a 16th repeat about equally, and librosa's own tempo picked a wrong one:
    on this loop 150, 155 and 160 read as 121, 103 and 130 (other trap loops: 140 as 112), beats up to 68 ms off
    the grid. bar_tempo() picks the beat that lines up with the bar. (Trap is felt at half time, so either octave
    counts; it now reports e.g. 70 with alt_bpm 140.)"""
    b = beats(trap_loop(bpm).astype(np.float32))
    assert any(x and abs(x - bpm) / bpm < 0.01 for x in (b["bpm"], b["alt_bpm"])), b["bpm"]
    eighth = 60 / bpm / 2
    t = np.array(b["beats"])
    assert np.median(np.abs(t - np.round(t / eighth) * eighth)) < 0.012  # on the 8th-note grid


def _save(y, path):
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((y * 32767).astype(np.int16).tobytes())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-c:a", "aac", "-b:a", "192k", str(path)], check=True)
    return path


@pytest.mark.parametrize("bpm", [90, 97.5, 128, 140, 174])
def test_s4_bpm_within_1_percent(bpm, tmp_path):
    """S4: beat times of a track with a known BPM match it within about 1%."""
    y = load_audio(_save(drum_loop(bpm), tmp_path / "loop.m4a"))
    b = beats(y)
    assert b["bpm"] == pytest.approx(bpm, rel=0.01)
    gaps = np.diff(b["beats"])
    assert np.median(np.abs(gaps - 60 / bpm)) < 0.012  # beats land on the grid, not just the average


def test_onset_time_and_strength(tmp_path):
    y = 0.01 * RNG.normal(0, 1, SR * 6)
    at = 3.217
    y[int(at * SR):int(at * SR) + int(0.3 * SR)] += _hit("snare", int(0.3 * SR))
    found = onsets(y, offset=100.0)
    big = max(found, key=lambda o: o["strength"])
    assert big["strength"] == 1.0 and big["t"] == pytest.approx(100 + at, abs=0.008)


def test_loudness_db(tmp_path):
    y = np.concatenate([np.zeros(SR * 2), 0.5 * np.sin(2 * np.pi * 440 * np.arange(SR * 2) / SR)])
    level = loudness(y)
    assert level[5]["db"] == -90.0
    assert level[30]["db"] == pytest.approx(-9.0, abs=0.3)  # RMS of a 0.5 sine is -9 dBFS


def test_measure_writes_files(clip_30fps, tmp_path):
    summary = measure(clip_30fps, tmp_path, offset=5.0)
    assert (tmp_path / "beats.json").exists() and (tmp_path / "loudness.json").exists()
    assert summary["duration_s"] == pytest.approx(10, abs=0.1)


@live
def test_s4_real_song(tmp_path):
    """Never Gonna Give You Up is 113 BPM."""
    from video_bridge.download import download

    d = download("https://www.youtube.com/watch?v=dQw4w9WgXcQ", tmp_path, 30, 90)
    summary = measure(d.video_1080, tmp_path, d.offset)
    assert summary["bpm"] == pytest.approx(113, rel=0.01)


@live
def test_real_trap_song(tmp_path):
    """Mask Off is about 150 BPM (felt at 75). Before bar_tempo() its 16th hi-hats made it read 100.5."""
    from video_bridge.download import download

    d = download("https://www.youtube.com/watch?v=xvZqHgFz51I", tmp_path, 60, 120)
    summary = measure(d.video_1080, tmp_path, d.offset)
    assert any(abs(x - m) / m < 0.02 for x in (summary["bpm"], summary["alt_bpm"]) for m in (150, 75)), summary["bpm"]


def test_steady_tone_has_no_hits(tmp_path):
    """A steady sine has nothing to hit on; it used to report 150 'onsets' scaled up to full strength."""
    wav = tmp_path / "sine.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=10", str(wav)],
                   check=True)
    hits = onsets(load_audio(wav))
    assert len(hits) <= 2 and all(h["strength"] < 0.6 for h in hits)
