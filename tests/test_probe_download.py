import json
import subprocess

import pytest

from conftest import live
from video_bridge.download import NeedLocalFile, download
from video_bridge.probe import ProbeInfo, choose_mode, parse_time, probe


def _info(duration):
    return ProbeInfo(source="x", is_local=False, title="", duration=duration, platform="youtube")


@pytest.mark.parametrize("raw, seconds", [
    ("23:38", 1418), ("1:02:03", 3723), ("84.2", 84.2), ("84.2s", 84.2), (90, 90), (None, None),
])
def test_parse_time(raw, seconds):
    assert parse_time(raw) == seconds


def test_parse_time_rejects_junk():
    with pytest.raises(ValueError):
        parse_time("soon")


def test_choose_mode():
    assert choose_mode(_info(45)) == "whole"
    assert choose_mode(_info(3600)) == "scan"
    assert choose_mode(_info(3600), start=1418) == "window"


def _stream(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,height:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    has_audio = any(s["codec_type"] == "audio" for s in data["streams"])
    return video["height"], float(data["format"]["duration"]), has_audio


def test_local_file_whole(clip_30fps, tmp_path):
    info = probe(str(clip_30fps))
    assert info.is_local and abs(info.duration - 10) < 0.2
    d = download(str(clip_30fps), tmp_path)
    assert d.video_1080 == clip_30fps and d.offset == 0
    height, duration, audio = _stream(d.video_720)
    assert height == 720 and abs(duration - 10) < 0.2 and audio


def test_local_file_window(clip_30fps, tmp_path):
    d = download(str(clip_30fps), tmp_path, start=2, end=5)
    assert d.offset == 2
    assert abs(_stream(d.video_1080)[1] - 3) < 0.2
    assert abs(_stream(d.video_720)[1] - 3) < 0.2


# S2: one Reel, one TikTok, one YouTube link with a timestamp, one broken link.
@live
@pytest.mark.parametrize("url", [
    "https://www.instagram.com/reel/CDUMkliABpa/",
    # Some TikTok posts are blocked by region ("Your IP address is blocked"); this one isn't.
    "https://www.tiktok.com/@cookierun_dev/video/7039716639834656002",
])
def test_s2_short_videos_download_whole(url, tmp_path):
    info = probe(url)
    assert choose_mode(info) == "whole"
    d = download(url, tmp_path)
    _, duration, audio = _stream(d.video_1080)
    # Instagram often leaves duration out of its metadata.
    assert (abs(duration - info.duration) < 1.5) if info.duration else duration > 1
    assert audio
    assert _stream(d.video_720)[0] <= 720


@live
@pytest.mark.parametrize("know_length", [True, False], ids=["whole-then-cut", "window-only"])
def test_s2_youtube_window_only(tmp_path, know_length):
    url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    info = probe(url)
    assert info.duration > 500
    start, end = parse_time("2:00"), parse_time("2:30")
    assert choose_mode(info, start, end) == "window"
    d = download(url, tmp_path, start, end, info.duration if know_length else None)
    height, duration, _ = _stream(d.video_1080)
    assert d.offset == 120 and abs(duration - 30) < 1.5 and height == 1080
    assert ("window cut on the PC" in d.method) == know_length
    assert [p.name for p in tmp_path.glob("source_1080*")] == [d.video_1080.name]  # whole video not kept


@live
def test_s2_broken_link_asks_for_file(tmp_path):
    with pytest.raises(NeedLocalFile, match="send the video as a local file"):
        download("https://www.youtube.com/watch?v=xxxxxxxxxxx", tmp_path)


@live
def test_probe_failure_is_reported_not_raised():
    info = probe("https://www.youtube.com/watch?v=xxxxxxxxxxx")
    assert info.error and info.duration is None


@pytest.fixture
def silent_clip(clip_30fps, tmp_path):
    path = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(clip_30fps), "-an", "-c:v", "copy", str(path)], check=True)
    return path


def _fake_routes(monkeypatch, clips):
    """Each yt-dlp route in turn 'downloads' the next clip (None = that route failed).
    Returns the list of (start, end) each route was asked for."""
    import shutil as sh
    from video_bridge import download as dl
    queue = list(clips)
    asked = []

    def fake(url, out_dir, start, end, browser, audio=False):
        asked.append((start, end))
        clip = queue.pop(0) if queue else None
        if clip is None:
            return None, "blocked"
        dst = out_dir / "source_1080.mp4"
        sh.copy(clip, dst)
        return dst, None

    monkeypatch.setattr(dl, "_ytdlp", fake)
    monkeypatch.setattr(dl, "_updated", True)
    monkeypatch.setattr(dl, "_browsers", lambda: ("firefox", "edge"))
    monkeypatch.delenv("COBALT_URL", raising=False)
    monkeypatch.delenv("VIDEO_BRIDGE_COOKIES", raising=False)
    return asked


def test_soundless_download_tries_cookies_for_sound(monkeypatch, tmp_path, silent_clip, clip_30fps):
    """E1: logged-out Instagram gave video only; the next route (browser cookies) gets the sound."""
    _fake_routes(monkeypatch, [silent_clip, clip_30fps])
    got = download("https://www.instagram.com/reel/x/", tmp_path / "media")
    assert got.has_audio and got.method == "yt-dlp with firefox cookies"
    assert "yt-dlp: video only, no sound" in got.attempts


def test_soundless_copy_is_used_when_nothing_better(monkeypatch, tmp_path, silent_clip):
    _fake_routes(monkeypatch, [silent_clip, None, None])
    got = download("https://www.instagram.com/reel/x/", tmp_path / "media")
    assert not got.has_audio and got.method == "yt-dlp (no sound)" and got.video_1080.exists()


def test_window_of_a_video_under_an_hour_is_cut_from_the_whole_download(monkeypatch, tmp_path, clip_30fps):
    asked = _fake_routes(monkeypatch, [clip_30fps])
    media = tmp_path / "media"
    got = download("https://www.youtube.com/watch?v=x", media, start=2, end=5, duration=10)
    assert asked == [(None, None)]  # the whole video, not --download-sections
    assert got.offset == 2 and abs(_stream(got.video_1080)[1] - 3) < 0.2 and abs(_stream(got.video_720)[1] - 3) < 0.2
    assert got.method == "yt-dlp (whole video, window cut on the PC)"
    assert sorted(p.name for p in media.iterdir()) == sorted([got.video_1080.name, got.video_720.name])


@pytest.mark.parametrize("duration", [None, 3601], ids=["length-unknown", "over-an-hour"])
def test_window_of_a_long_or_unknown_video_downloads_only_the_window(monkeypatch, tmp_path, clip_30fps, duration):
    asked = _fake_routes(monkeypatch, [clip_30fps])
    got = download("https://www.youtube.com/watch?v=x", tmp_path / "media", start=2, end=5, duration=duration)
    assert asked == [(2, 5)]
    assert got.offset == 2 and got.method == "yt-dlp"
