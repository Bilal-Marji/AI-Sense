import json

import pytest

from conftest import live
from video_bridge.gemini import client as gc
from video_bridge.gemini.schema import Breakdown

CUE = {"t": 1.0, "t_end": 2.5, "kind": "sync", "what": "logo scales up", "visual_link": "", "sound_link": "kick",
       "too_fast": False, "confidence": "high", "evidence": "scale starts on the kick"}

VIDEO = gc.types.Part(text="(video)")


def quota_429(per, delay="26s"):
    quota_id = {"minute": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
                "day": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}[per]
    return (429, [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
                  {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}])


@pytest.fixture(autouse=True)
def fresh_quota_state():
    gc._recent.clear()
    gc._spent_today.clear()


class FakeModels:
    """Fails with the given codes in order, then succeeds. A code can be (code, details)."""

    def __init__(self, codes):
        self.codes, self.seen = list(codes), []

    def generate_content(self, model, contents, config):
        self.seen.append(model)
        if self.codes:
            code, details = self.codes.pop(0) if isinstance(self.codes[0], tuple) else (self.codes.pop(0), [])
            raise gc.errors.APIError(code, {"error": {"code": code, "status": "X", "message": "x", "details": details}})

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


@pytest.mark.parametrize("code", [504, 500, 502])
def test_server_error_moves_to_next_model_without_retrying(monkeypatch, code):
    """E2 on the PC: the audio pass got 504 DEADLINE_EXCEEDED and failed outright instead of trying the next model."""
    g = _gemini([code], monkeypatch)
    res = g.generate(VIDEO, "p")
    assert g.client.models.seen == ["gemini-4-hydrogen", "gemini-3.8-flash"] and res.model == "gemini-3.8-flash"


def test_failed_attempts_say_how_long_they_took(monkeypatch):
    clock = [1000.0]

    class SlowModels(FakeModels):
        def generate_content(self, model, contents, config):
            clock[0] += 92 if self.codes else 5
            return super().generate_content(model, contents, config)

    g = _gemini([504], monkeypatch)
    g.client.models = SlowModels([504])
    monkeypatch.setattr(gc.time, "time", lambda: clock[0])
    res = g.generate(VIDEO, "p")
    assert res.failures == ["gemini-4-hydrogen: 504 X after 92 s"]
    assert g.calls[0] == {"model": "gemini-4-hydrogen", "ok": False, "error": 504, "seconds": 92.0}
    assert g.calls[1]["ok"] and g.calls[1]["seconds"] == 5.0


def test_models_with_a_fallback_get_a_shorter_timeout(monkeypatch):
    """A busy model hands over sooner; the last one, with nothing after it, keeps the full timeout."""
    timeouts = []

    class Recording(FakeModels):
        def generate_content(self, model, contents, config):
            timeouts.append((model, config.http_options.timeout))
            return super().generate_content(model, contents, config)

    g = _gemini([], monkeypatch)
    g.client.models = Recording([504, 504])
    assert g.generate(VIDEO, "p").model == "gemini-3.5-flash-lite"
    assert timeouts == [("gemini-4-hydrogen", gc.EARLY_MODEL_TIMEOUT_S * 1000),
                        ("gemini-3.8-flash", gc.EARLY_MODEL_TIMEOUT_S * 1000),
                        ("gemini-3.5-flash-lite", gc.REQUEST_TIMEOUT_S * 1000)]
    assert gc.EARLY_MODEL_TIMEOUT_S < gc.REQUEST_TIMEOUT_S
    assert gc.Gemini(key="test", models=["only-one"]).timeout_s("only-one") == gc.REQUEST_TIMEOUT_S


def test_other_errors_are_raised(monkeypatch):
    g = _gemini([400], monkeypatch)
    with pytest.raises(gc.errors.APIError):
        g.generate(VIDEO, "p")


def test_per_minute_429_waits_for_the_same_model(monkeypatch):
    waits = []
    g = _gemini([quota_429("minute", "26s")], monkeypatch)
    monkeypatch.setattr(gc.time, "sleep", waits.append)
    res = g.generate(VIDEO, "p")
    assert res.model == "gemini-4-hydrogen" and g.client.models.seen == ["gemini-4-hydrogen"] * 2
    assert waits == [27.0] and "waited 26 s" in res.failures[0]


def test_long_per_minute_wait_falls_back(monkeypatch):
    g = _gemini([quota_429("minute", "300s")], monkeypatch)
    assert g.generate(VIDEO, "p").model == "gemini-3.8-flash"


def test_per_day_429_skips_model_for_the_day(monkeypatch):
    g = _gemini([quota_429("day")], monkeypatch)
    assert g.generate(VIDEO, "p").model == "gemini-3.8-flash"
    g.client.models.seen.clear()
    res = g.generate(VIDEO, "p")
    assert g.client.models.seen == ["gemini-3.8-flash"], "hydrogen should not be asked again today"
    assert "daily free quota already used up" in res.failures[0]


def test_pacing_under_rpm(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(gc.time, "time", lambda: clock[0])
    monkeypatch.setattr(gc.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    for _ in range(4):
        gc._pace("gemini-4-hydrogen")  # 5 a minute allowed, minus one of headroom
    assert clock[0] == 1000.0
    gc._pace("gemini-4-hydrogen")      # the 5th waits for the first to leave the 60 s window
    assert 1060 <= clock[0] <= 1061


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
