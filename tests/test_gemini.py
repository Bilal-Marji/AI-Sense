import json

import pytest

from conftest import live
from video_bridge.gemini import client as gc
from video_bridge.gemini.schema import Breakdown

CUE = {"t": 1.0, "t_end": 2.5, "kind": "sync", "what": "logo scales up", "visual_link": "", "sound_link": "kick",
       "too_fast": False, "confidence": "high", "evidence": "scale starts on the kick"}

VIDEO = gc.types.Part(text="(video)")


class FakeModels:
    """Fails with the given codes in order, then succeeds."""

    def __init__(self, codes):
        self.codes, self.seen = list(codes), []

    def generate_content(self, model, contents, config):
        self.seen.append(model)
        if self.codes:
            code = self.codes.pop(0)
            raise gc.errors.APIError(code, {"error": {"code": code, "status": "X", "message": "x"}})

        class R:
            parsed = Breakdown.model_validate({"summary": "s", "cues": [CUE]})
            text = ""

            class usage_metadata:
                prompt_token_count, candidates_token_count = 100, 20
        return R()


def _gemini(codes, monkeypatch):
    monkeypatch.setattr(gc.time, "sleep", lambda s: None)
    g = gc.Gemini(key="test")
    g.client = type("FakeClient", (), {"models": FakeModels(codes)})()
    return g


def test_429_moves_to_next_model(monkeypatch):
    g = _gemini([429], monkeypatch)
    res = g.generate(VIDEO, "p")
    assert g.client.models.seen == ["gemini-4-hydrogen", "gemini-3.8-flash"] and res.model == "gemini-3.8-flash"


def test_503_retries_same_model_first(monkeypatch):
    g = _gemini([503, 503], monkeypatch)
    res = g.generate(VIDEO, "p")
    assert res.model == "gemini-4-hydrogen" and len(g.client.models.seen) == 3


def test_all_busy_waits_then_gives_up(monkeypatch):
    g = _gemini([429] * 6, monkeypatch)
    with pytest.raises(gc.AllModelsBusy):
        g.generate(VIDEO, "p")
    assert len(g.client.models.seen) == 6  # three models, two rounds


def test_other_errors_are_raised(monkeypatch):
    g = _gemini([400], monkeypatch)
    with pytest.raises(gc.errors.APIError):
        g.generate(VIDEO, "p")


def test_shift_times():
    data = gc.shift_times({"cues": [dict(CUE)]}, 1418.0)
    assert data["cues"][0]["t"] == 1419.0 and data["cues"][0]["t_end"] == 1420.5


def test_no_key(monkeypatch):
    monkeypatch.setattr(gc, "api_key", lambda: None)
    with pytest.raises(gc.NoKey):
        gc.Gemini()


@live
def test_s6_pass1_json(tmp_path):
    """S6: pass 1 on a 30 s clip gives valid JSON matching the schema, with confidence and evidence on each cue."""
    import subprocess
    from pathlib import Path

    src = Path("tmp/u3/clip5.mp4")
    if not src.exists():
        pytest.skip("needs tmp/u3/clip5.mp4 from U3")
    clip = tmp_path / "clip30.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "20", "-t", "30", "-i", str(src), "-c:v", "libx264",
                    "-c:a", "aac", str(clip)], check=True)
    data = gc.Gemini().pass1(clip, tmp_path, offset=20.0)
    saved = json.loads((tmp_path / "gemini_pass1.json").read_text(encoding="utf-8"))
    Breakdown.model_validate({"summary": saved["summary"], "cues": saved["cues"]})
    assert len(data["cues"]) >= 3
    for cue in data["cues"]:
        assert cue["confidence"] in ("high", "medium", "low") and cue["evidence"].strip()
        assert 19.5 <= cue["t"] <= cue["t_end"] <= 50.5
    print(json.dumps(saved["meta"]), len(data["cues"]), "cues")
