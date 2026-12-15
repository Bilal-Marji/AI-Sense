"""Upload, poll ACTIVE, and a race between models so one slow or busy model doesn't hold a pass up."""

import json
import logging
import os
import queue
import re
import threading
import subprocess
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from video_bridge.gemini import prompts
from video_bridge.gemini.schema import Answer, Breakdown, Closeups

log = logging.getLogger(__name__)

# Best first. generate() starts the best model and starts the next one as soon as the first fails (429, 503, 500,
# 502, 504, timeout) or is slower than its share of media should take; the first answer wins.
MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]

# Free-tier limits from AI Studio, read 2026-12-14. Google changes these; recheck there.
FREE_TIER_LIMITS = {
    "gemini-4-hydrogen": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-3.8-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
    "gemini-3.5-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500},
}

# Measured on gemini-4-hydrogen (tests U1 and U3).
TOKENS_PER_SECOND = {1: 106, 24: 1850}
# An audio-only upload: 911 prompt tokens for the 31 s Reel, 11,620 for a 5 min window.
AUDIO_TOKENS_PER_SECOND = 37

# How long a model gets before the next one is started alongside it. Gemini's own time grows with the media sent:
# successful calls took 2-10 s on flash-lite (1k-27k prompt tokens) and 70 s on gemini-3.8-flash for a 5 min
# window at 1 fps (27k tokens). Before this, models were tried one at a time, so a 31 s Reel whose answer took
# 1.8 s spent nearly 10 minutes on 120 s timeouts and 10 s retry waits (2026-12-15).
PATIENCE_BASE_S = 20
PATIENCE_PER_1K_TOKENS_S = 3
PATIENCE_UNKNOWN_S = 60  # media length unknown (a whole YouTube video read from its link)
# A model that just failed with 503, 504, 500, 502 or a timeout goes to the back of the line for this long,
# so the next pass doesn't spend another minute or two finding out.
STRUGGLING_S = 600

# A request has hung for about 14 minutes, so every call needs a timeout. The SDK also hands it to the server as
# its deadline, which then answers 504 DEADLINE_EXCEEDED just before it.
REQUEST_TIMEOUT_S = 180
# A model with another one after it in the list gives up sooner. On a busy morning (2026-12-15) gemini-3.8-flash
# ran into the 180 s deadline on every pass of a 5 min window, and flash-lite then answered in 8-10 s; successful
# calls on such a window took 50-70 s. The last model keeps the full timeout, since nothing comes after it.
EARLY_MODEL_TIMEOUT_S = 120
# If every model failed, one more round after a pause: a full minute if a per-minute quota was hit, else a short one.
RETRY_WAIT_S = 62
ROUND_WAIT_S = 15
# 503 "high demand" often clears within seconds, so the same model is tried again a little later, while the next
# model is already running.
RETRIES_ON_503 = 2
WAIT_ON_503_S = 10
# Other server errors aren't retried on the same model. A 504 DEADLINE_EXCEEDED means the model ran out of time on
# this request (seen on the audio pass of a 5 min window, YouTube link and upload alike), so retrying the same
# model would most likely time out again.
NEXT_MODEL_ON = {500, 502, 504}
ACTIVE_TIMEOUT_S = 600
# A per-minute 429 says how long to wait ("retry in 26s"). Up to this limit the model is tried again after that
# wait, in case the models after it fail too.
MAX_WAIT_FOR_MINUTE_S = 65

# Shared by every Gemini() in this process (the pipeline runs calls on several threads).
_lock = threading.Lock()
_recent: dict[str, deque] = {}       # model -> times of recent requests, for pacing under the RPM limit
_spent_today: dict[str, str] = {}    # model -> Pacific date its daily quota ran out (Google resets then)
_struggling: dict[str, float] = {}   # model -> time until which it's tried last (see STRUGGLING_S)


class NoKey(Exception):
    """No GEMINI_API_KEY in .env or the environment."""


class AllModelsBusy(Exception):
    """Every model in MODELS failed, even after waiting."""


@dataclass
class Result:
    data: dict
    model: str
    prompt_tokens: int
    output_tokens: int
    seconds: float
    # Attempts that failed before this answer, e.g. "gemini-4-hydrogen: 429 RESOURCE_EXHAUSTED".
    failures: list[str] = field(default_factory=list)


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def api_key() -> str | None:
    # The repo's .env first (the MCP server may start in any folder), then one in the current folder.
    load_dotenv(ENV_FILE)
    load_dotenv()
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    return key if key and key != "paste-yours-here" else None


class Gemini:
    def __init__(self, key: str | None = None, models: list[str] | None = None):
        key = key or api_key()
        if not key:
            raise NoKey("No Gemini key. Paste one into .env as GEMINI_API_KEY=... (free from Google AI Studio).")
        self.client = genai.Client(api_key=key)
        self.models = models or MODELS
        self.calls: list[dict] = []

    def timeout_s(self, model: str) -> int:
        """The full timeout for the last model in the list; a shorter one while there's still another to try."""
        return REQUEST_TIMEOUT_S if model == self.models[-1] else EARLY_MODEL_TIMEOUT_S

    def upload(self, path: Path) -> types.File:
        """Upload a video and wait until Gemini can read it."""
        f = self.client.files.upload(file=str(path))
        deadline = time.time() + ACTIVE_TIMEOUT_S
        while f.state.name != "ACTIVE":
            if f.state.name == "FAILED":
                raise RuntimeError(f"Gemini couldn't process {path.name}: {f.error}")
            if time.time() > deadline:
                raise TimeoutError(f"{path.name} wasn't ready after {ACTIVE_TIMEOUT_S} s")
            time.sleep(2)
            f = self.client.files.get(name=f.name)
        return f

    def delete(self, f: types.File) -> None:
        try:
            self.client.files.delete(name=f.name)
        except errors.APIError:
            pass  # Files expire on their own after 48 hours.

    def generate(self, video: types.Part | list[types.Part], prompt: str, schema: type[BaseModel] = Breakdown,
                 times: str = prompts.TIMES, media_s: float | None = None) -> Result:
        """One request, raced across models. Returns the parsed JSON of the first answer.

        media_s: length of a whole uploaded file, so the patience can be sized (parts with start and end offsets
        carry their own length)."""
        videos = video if isinstance(video, list) else [video]
        contents = types.Content(role="user", parts=[*videos, types.Part(text=prompts.build(prompt, times))])
        patience = patience_s(estimate_tokens(videos, media_s))
        failures: list[str] = []
        minute_limit = False
        for round_ in range(2):
            if round_:
                wait = RETRY_WAIT_S if minute_limit else ROUND_WAIT_S
                log.warning("All models busy; waiting %s s", wait)
                time.sleep(wait)
            line = []
            for model in _by_health(self.models):
                if _spent_today.get(model) == _pacific_date():
                    failures.append(f"{model}: daily free quota already used up")
                else:
                    line.append(model)
            res, hit = self._race(line, contents, schema, patience, failures)
            if res:
                return res
            minute_limit = minute_limit or hit
        raise AllModelsBusy("Gemini is busy or out of free quota on every model:\n  " + "\n  ".join(failures))

    def _race(self, line: list[str], contents, schema, patience: float, failures: list[str]):
        """Start line[0]; start the next model when one fails or the newest has run past `patience`.
        Returns (Result or None, whether a per-minute limit was hit). Requests that lose keep running in the
        background until they finish or time out; their answers are dropped."""
        events: queue.Queue = queue.Queue()  # one per round, so a late answer from an earlier round is ignored
        waiting = list(line)
        retries: list[tuple[float, str]] = []  # (when, model): tries again later, while others run
        tries: dict[str, int] = {}
        running, newest = 0, 0.0
        minute_limit = False

        def start(model):
            nonlocal running, newest
            running += 1
            newest = time.time()
            tries[model] = tries.get(model, 0) + 1
            threading.Thread(target=self._attempt, args=(model, contents, schema, events), daemon=True).start()

        def start_next():
            if waiting:
                start(waiting.pop(0))

        start_next()
        while running or retries or waiting:
            now = time.time()
            for due in [r for r in retries if r[0] <= now]:
                retries.remove(due)
                start(due[1])
            if not running:
                if waiting:
                    start_next()
                    continue
                if not retries:
                    break
            deadlines = [w for w, _ in retries] + ([newest + patience] if waiting and running else [])
            try:
                kind, model, payload, took = events.get(
                    timeout=max(0.01, min(deadlines) - time.time()) if deadlines else None)
            except queue.Empty:
                if waiting and running and time.time() >= newest + patience:
                    start_next()  # the running model is slower than this much media should take
                continue
            running -= 1
            if kind == "ok":
                try:
                    data = _parse(payload, schema)
                except Exception as e:  # noqa: BLE001 - a garbled answer is one more failed attempt
                    failures.append(f"{model}: unreadable answer ({type(e).__name__}) after {took:.0f} s")
                    self.calls.append({"model": model, "ok": False, "error": "unreadable", "seconds": took})
                    start_next()
                    continue
                with _lock:
                    _struggling.pop(model, None)
                u = payload.usage_metadata
                res = Result(data, model, u.prompt_token_count or 0, u.candidates_token_count or 0, took, failures)
                self.calls.append({"model": model, "ok": True, "prompt_tokens": res.prompt_tokens,
                                   "output_tokens": res.output_tokens, "seconds": took})
                return res, minute_limit
            e = payload
            if isinstance(e, errors.APIError):
                failures.append(f"{model}: {e.code} {e.status} after {took:.0f} s")
                self.calls.append({"model": model, "ok": False, "error": e.code, "seconds": took})
                if e.code == 429:
                    per, delay = quota_info(e)
                    if per == "day":
                        _spent_today[model] = _pacific_date()
                        failures[-1] += " (daily quota used up)"
                    elif per == "minute":
                        minute_limit = True
                        if delay is not None and delay <= MAX_WAIT_FOR_MINUTE_S and tries[model] == 1:
                            failures[-1] += f" (per-minute limit; trying again in {delay:.0f} s)"
                            retries.append((time.time() + delay + 1, model))
                elif e.code == 503 or e.code in NEXT_MODEL_ON:
                    _mark_struggling(model)
                    if e.code == 503 and tries[model] <= RETRIES_ON_503:
                        retries.append((time.time() + WAIT_ON_503_S, model))
                else:
                    raise e
            elif "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower():
                failures.append(f"{model}: timed out after {self.timeout_s(model)} s")
                self.calls.append({"model": model, "ok": False, "error": "timeout", "seconds": took})
                _mark_struggling(model)
            else:
                raise e
            start_next()
        return None, minute_limit

    def _attempt(self, model: str, contents, schema, events: queue.Queue) -> None:
        """One request on its own thread. Puts ("ok" | "error", model, response | exception, seconds)."""
        _pace(model)
        t0 = time.time()
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            http_options=types.HttpOptions(timeout=self.timeout_s(model) * 1000),
        )
        try:
            r = self.client.models.generate_content(model=model, contents=contents, config=config)
            events.put(("ok", model, r, round(time.time() - t0, 1)))
        except Exception as e:  # noqa: BLE001 - handed to the race, which decides
            events.put(("error", model, e, round(time.time() - t0, 1)))

    def pass1(self, video: Path, out_dir: Path, offset: float = 0.0, fps: float = 1.0) -> dict:
        """Big-picture pass over a whole clip. Writes gemini_pass1.json in original-video time."""
        f = self.upload(video)
        try:
            part = types.Part(file_data=types.FileData(file_uri=f.uri, mime_type=f.mime_type),
                              video_metadata=types.VideoMetadata(fps=fps))
            res = self.generate(part, prompts.PASS1, media_s=media_seconds(video))
        finally:
            self.delete(f)
        return _save(res, offset, Path(out_dir) / "gemini_pass1.json", fps=fps)

    def pass1_youtube(self, url: str, out_dir: Path, start: float | None = None, end: float | None = None,
                      fps: float = 1.0) -> dict:
        """Pass 1 straight from a public YouTube link, so it can run while our own download is going."""
        res = self.generate(youtube_part(url, start, end, fps), prompts.PASS1, times=prompts.TIMES_FULL_VIDEO)
        # Asked for full-video times; if the answer clearly counts from the clip start instead, shift it.
        offset = start if start and _looks_clip_relative(res.data, start, end) else 0.0
        return _save(res, offset, Path(out_dir) / "gemini_pass1.json", fps=fps, source="youtube link")

    def audio_youtube(self, url: str, out_dir: Path, start: float | None = None, end: float | None = None) -> dict:
        """Audio-only pass straight from a public YouTube link."""
        prompt = prompts.AUDIO + " Listen to the soundtrack only; ignore the picture."
        res = self.generate(youtube_part(url, start, end, fps=0.2), prompt, times=prompts.TIMES_FULL_VIDEO)
        offset = start if start and _looks_clip_relative(res.data, start, end) else 0.0
        return _save(res, offset, Path(out_dir) / "gemini_audio.json", source="youtube link")

    def closeups(self, f: types.File, windows: list[tuple[float, float]], offset: float, out_dir: Path) -> dict:
        """All close-up windows in one request (the free tier allows few requests a day).
        windows are in original-video time; writes gemini_closeup.json."""
        local = [(a - offset, b - offset) for a, b in windows]
        parts = [file_part(f, a, b, fps=24) for a, b in local]
        res = self.generate(parts, prompts.closeups(local), Closeups, times=prompts.TIMES_FILE)
        cues = []
        for w in res.data["windows"]:
            if 1 <= w["window"] <= len(local):
                a, b = local[w["window"] - 1]
                _fix_window_times(w["cues"], a, b)
                for c in w["cues"]:
                    c["window"] = w["window"]
                    cues.append(c)
        res.data = {"windows": [{"window": i, "start": a, "end": b} for i, (a, b) in enumerate(windows, start=1)],
                    "cues": cues}
        return _save(res, offset, Path(out_dir) / "gemini_closeup.json", fps=24)

    def ask(self, f: "types.File | str", start: float, end: float, question: str, offset: float,
            fps: float = 24) -> dict:
        """A follow-up question about one window. start/end in original-video time. f is an uploaded file,
        or a YouTube link when nothing could be downloaded (Gemini then reads the link itself)."""
        if isinstance(f, str):
            offset, a, b = 0.0, start, end
            part = youtube_part(f, a, b, fps)
        else:
            a, b = start - offset, end - offset
            part = file_part(f, a, b, fps)
        res = self.generate(part, prompts.question(question, a, b), Answer, times=prompts.TIMES_FILE)
        res.data["window_relative"] = _fix_window_times(res.data["cues"], a, b)
        return _save_quiet(res, offset)

    def audio(self, video: Path, out_dir: Path, offset: float = 0.0) -> dict:
        """Audio-only pass: every layer, when it enters and leaves, and what it does for the mood."""
        with tempfile.TemporaryDirectory() as tmp:
            track = Path(tmp, "audio.m4a")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-c:a", "aac", "-b:a", "160k",
                            str(track)], check=True)
            seconds = media_seconds(track)
            f = self.upload(track)
        try:
            res = self.generate(types.Part(file_data=types.FileData(file_uri=f.uri, mime_type=f.mime_type)),
                                prompts.AUDIO, media_s=seconds)
        finally:
            self.delete(f)
        return _save(res, offset, Path(out_dir) / "gemini_audio.json")


def quota_info(e: errors.APIError) -> tuple[str | None, float | None]:
    """From a 429: which limit was hit ("minute" or "day") and how long Google says to wait."""
    body = e.details if isinstance(e.details, dict) else {}
    details = body.get("error", body).get("details", []) or []
    per, delay = None, None
    for d in details:
        kind = d.get("@type", "")
        if kind.endswith("QuotaFailure"):
            ids = " ".join(v.get("quotaId", "") for v in d.get("violations", []))
            per = "day" if "PerDay" in ids else "minute" if "PerMinute" in ids else per
        elif kind.endswith("RetryInfo"):
            m = re.match(r"([\d.]+)s", d.get("retryDelay", ""))
            delay = float(m.group(1)) if m else None
    return per, delay


def _pace(model: str) -> None:
    """Wait if this model already had its per-minute allowance of requests in the last 60 s.

    One request of headroom: in a live test Google returned a per-minute 429 on the 15th request of
    a 15-a-minute model (failed attempts seem to count too).
    """
    rpm = (FREE_TIER_LIMITS.get(model) or {}).get("rpm")
    if not rpm:
        return
    rpm = max(1, rpm - 1)
    while True:
        with _lock:
            q = _recent.setdefault(model, deque())
            now = time.time()
            while q and now - q[0] >= 60:
                q.popleft()
            if len(q) < rpm:
                q.append(now)
                return
            wait = 60 - (now - q[0]) + 0.5
        log.info("Pacing %s: waiting %.0f s", model, wait)
        time.sleep(wait)


def _mark_struggling(model: str) -> None:
    with _lock:
        _struggling[model] = time.time() + STRUGGLING_S


def _by_health(models: list[str]) -> list[str]:
    """Models in order of preference, but any that failed in the last STRUGGLING_S go last."""
    now = time.time()
    fine = [m for m in models if _struggling.get(m, 0) <= now]
    return fine + [m for m in models if m not in fine]


def _tokens_per_second(fps: float) -> float:
    lo, hi = TOKENS_PER_SECOND[1], TOKENS_PER_SECOND[24]
    return lo + (hi - lo) * (fps - 1) / 23


def _offset_s(value: str | None) -> float | None:
    return float(value.rstrip("s")) if value else None


def estimate_tokens(parts: list[types.Part], media_s: float | None = None) -> float | None:
    """Roughly how many prompt tokens the media will cost, or None if a part's length is unknown."""
    total = 0.0
    for p in parts:
        fd, vm = p.file_data, p.video_metadata
        if fd is None:
            continue
        a, b = (_offset_s(vm.start_offset), _offset_s(vm.end_offset)) if vm else (None, None)
        seconds = b - a if a is not None and b is not None else media_s
        if seconds is None:
            return None
        if (fd.mime_type or "").startswith("audio"):
            total += seconds * AUDIO_TOKENS_PER_SECOND
        else:
            total += seconds * _tokens_per_second(vm.fps if vm and vm.fps else 1.0)
    return total


def patience_s(tokens: float | None) -> float:
    """How long the newest model gets before the next one is started alongside it."""
    if tokens is None:
        return PATIENCE_UNKNOWN_S
    return PATIENCE_BASE_S + PATIENCE_PER_1K_TOKENS_S * tokens / 1000


def media_seconds(path: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(path)], capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _pacific_date() -> str:
    # Free-tier daily quotas reset at midnight Pacific time.
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def _fix_window_times(cues, a, b) -> bool:
    """Times should be on the file's timeline; if they clearly count from the window start, shift them.
    Returns True if they were shifted."""
    if cues and a > (b - a) + 0.5 and max(c["t"] for c in cues) <= (b - a) + 0.5:
        for c in cues:
            c["t"], c["t_end"] = c["t"] + a, c["t_end"] + a
        return True
    return False


def file_part(f: types.File, start: float | None = None, end: float | None = None, fps: float = 1.0) -> types.Part:
    """A window of an uploaded file. start and end are on the file's own timeline."""
    meta = types.VideoMetadata(fps=fps, start_offset=f"{start:.3f}s" if start is not None else None,
                               end_offset=f"{end:.3f}s" if end is not None else None)
    return types.Part(file_data=types.FileData(file_uri=f.uri, mime_type=f.mime_type), video_metadata=meta)


def youtube_part(url: str, start: float | None = None, end: float | None = None, fps: float = 1.0) -> types.Part:
    """Gemini reads a public YouTube link itself, so it can start before our own download ends."""
    meta = types.VideoMetadata(fps=fps, start_offset=f"{start}s" if start is not None else None,
                               end_offset=f"{end}s" if end is not None else None)
    return types.Part(file_data=types.FileData(file_uri=url), video_metadata=meta)


def shift_times(data: dict, offset: float) -> dict:
    """Clip time -> original-video time."""
    for cue in data.get("cues", []):
        for k in ("t", "t_end"):
            cue[k] = round(float(cue[k]) + offset, 3)
    return data


def _looks_clip_relative(data, start, end):
    times = [c["t"] for c in data.get("cues", [])]
    if not times:
        return False
    return min(times) < start - 1 and (end is None or max(times) <= end - start + 1)


def _parse(r, schema):
    if r.parsed is not None:
        return r.parsed.model_dump(mode="json") if isinstance(r.parsed, BaseModel) else r.parsed
    return schema.model_validate_json(r.text).model_dump(mode="json")


def _save_quiet(res: Result, offset: float) -> dict:
    data = shift_times(res.data, offset)
    data["meta"] = {"model": res.model, "prompt_tokens": res.prompt_tokens, "seconds": res.seconds,
                    "failed_first": res.failures}
    return data


def _save(res: Result, offset: float, path: Path, **extra) -> dict:
    data = shift_times(res.data, offset)
    data["meta"] = {"model": res.model, "prompt_tokens": res.prompt_tokens, "output_tokens": res.output_tokens,
                    "seconds": res.seconds, "offset": offset, "failed_first": res.failures, **extra}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return data
