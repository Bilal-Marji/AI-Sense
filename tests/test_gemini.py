import json
import threading
import time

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
    gc._struggling.clear()


def _ok_response():
    class R:
        parsed = Breakdown.model_validate({"summary": "s", "cues": [CUE]})
        text = ""

        class usage_metadata:
            prompt_token_count, candidates_token_count = 100, 20
    return R()


class Scripted:
    """Per model, what each call does in turn: a status code to fail with, ("ok", seconds) to answer after that
    long, or (code, details). Calls past the script answer at once. Waits use Event.wait, since the tests
    replace time.sleep."""

    def __init__(self, script):
        self.script, self.seen, self.lock = {m: list(s) for m, s in script.items()}, [], threading.Lock()

    def generate_content(self, model, contents, config):
        with self.lock:
            self.seen.append(model)
            steps = self.script.get(model, [])
            step = steps.pop(0) if steps else ("ok", 0)
        if isinstance(step, tuple) and step[0] == "ok":
            threading.Event().wait(step[1])
            return _ok_response()
        code, details = step if isinstance(step, tuple) else (step, [])
        raise gc.errors.APIError(code, {"error": {"code": code, "status": "X", "message": "x", "details": details}})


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


def test_503_starts_the_next_model_at_once_and_retries_later(monkeypatch):
    """A 503 used to cost 10 s of waiting, twice, before the next model was even tried."""
    monkeypatch.setattr(gc, "WAIT_ON_503_S", 0.2)
    g = _gemini([], monkeypatch)
    g.client.models = Scripted({"gemini-4-hydrogen": [503, ("ok", 0)], "gemini-3.8-flash": [("ok", 3)]})
    t = time.monotonic()
    res = g.generate(VIDEO, "p")
    assert res.model == "gemini-4-hydrogen" and time.monotonic() - t < 1.5
    assert g.client.models.seen[:3] == ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-4-hydrogen"]


def test_a_slow_model_gets_company_after_its_patience(monkeypatch):
    """The Reel's audio pass waited 120 s on each of two models; flash-lite then answered in 1.8 s."""
    monkeypatch.setattr(gc, "patience_s", lambda tokens: 0.2)
    g = _gemini([], monkeypatch)
    g.client.models = Scripted({"gemini-4-hydrogen": [("ok", 3)], "gemini-3.8-flash": [("ok", 3)]})
    t = time.monotonic()
    res = g.generate(VIDEO, "p")
    assert res.model == "gemini-3.5-flash-lite" and time.monotonic() - t < 1.5
    assert g.client.models.seen == ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]


def test_the_better_model_wins_when_it_answers_in_time(monkeypatch):
    g = _gemini([], monkeypatch)
    g.client.models = Scripted({"gemini-4-hydrogen": [("ok", 0.3)]})
    assert g.generate(VIDEO, "p").model == "gemini-4-hydrogen"
    assert g.client.models.seen == ["gemini-4-hydrogen"]


def test_a_model_that_just_failed_goes_last_next_time(monkeypatch):
    """On the Reel the close-up pass tried gemini-3.8-flash again after it had just failed the other passes."""
    g = _gemini([504], monkeypatch)
    g.generate(VIDEO, "p")
    g.client.models.seen.clear()
    g.generate(VIDEO, "p")
    assert g.client.models.seen == ["gemini-3.8-flash"]
    assert gc._by_health(gc.MODELS) == ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen"]
    gc._struggling["gemini-4-hydrogen"] = time.time() - 1  # STRUGGLING_S later
    assert gc._by_health(gc.MODELS) == gc.MODELS


def test_patience_grows_with_the_media():
    audio = gc.types.Part(file_data=gc.types.FileData(file_uri="u", mime_type="audio/mp4"))
    video_1fps = gc.types.Part(file_data=gc.types.FileData(file_uri="u", mime_type="video/mp4"),
                               video_metadata=gc.types.VideoMetadata(fps=1))
    f = gc.types.File(uri="u", mime_type="video/mp4")
    assert 20 < gc.patience_s(gc.estimate_tokens([audio], 31)) < 30           # the Reel's audio: 911 tokens
    assert 90 < gc.patience_s(gc.estimate_tokens([video_1fps], 300)) < 130    # 3.8-flash took 70 s on this
    closeups = [gc.file_part(f, a, a + 1.7, fps=24) for a in (3.0, 10.0, 19.0, 23.0)]
    assert 12_000 < gc.estimate_tokens(closeups) < 13_500                     # 12,560 measured on the Reel
    assert gc.estimate_tokens([gc.youtube_part("https://youtu.be/x")]) is None
    assert gc.patience_s(None) == gc.PATIENCE_UNKNOWN_S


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


def test_per_minute_429_starts_the_next_model_and_tries_again_later(monkeypatch):
    monkeypatch.setattr(gc, "RETRIES_ON_503", 0)
    g = _gemini([], monkeypatch)
    g.client.models = Scripted({"gemini-4-hydrogen": [quota_429("minute", "0.2s"), ("ok", 0)],
                                "gemini-3.8-flash": [503], "gemini-3.5-flash-lite": [503]})
    res = g.generate(VIDEO, "p")
    assert res.model == "gemini-4-hydrogen"
    assert g.client.models.seen == ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite",
                                    "gemini-4-hydrogen"]
    assert "trying again in 0 s" in res.failures[0]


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
