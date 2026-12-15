"""The tools over HTTPS, for the Claude chat on the phone (a claude.ai custom connector).

Runs on the PC next to the stdio server and does the same work. Differences, because chat Claude can't open files
on the PC: results come back in the replies (cue sheet and overview frames inline, read_result for the rest), and
measure_track takes a song link. It is also narrower on purpose: web links only, and it reads analysis folders only.
Reached through a tunnel (Tailscale Funnel) at VIDEO_BRIDGE_PUBLIC_URL, behind an OAuth login with a passphrase.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from video_bridge import mcp_server as _local
from video_bridge.remote_auth import LOGIN_PATH, PassphraseProvider

DEFAULT_PORT = 8765
AUTH_STORE = _local.STATE_DIR / "remote_auth.json"
# The last folder analyzed from chat. Separate from the stdio server's, so a Claude Code session on the PC
# doesn't change which video frames() looks at from the phone.
LAST_FOLDER = _local.STATE_DIR / "remote_last_folder.txt"
PAGE_CHARS = 40_000
MAX_INLINE_SHEETS = _local.MAX_INLINE_SHEETS
JPEG_QUALITY = 80  # contact sheets are ~400 KB at the pipeline's quality; this keeps phone replies light

INSTRUCTIONS = (
    "Video Bridge watches and listens to videos on the user's PC. Whenever a message has a video link (YouTube, "
    "Instagram Reel, TikTok), call analyze() first, before answering anything about the video, even if the "
    "question sounds answerable from the title. Its reply contains the cue sheet (one timeline: perceived by "
    "Gemini, measured by the PC, or both) and overview frames. Gemini is the source for what is seen and heard; the "
    "PC's measurements are the source for exact timing. Use read_result() for any other file (transcript.json, "
    "beats.json, motion.json, scenes.json), frames() to look at a moment, and ask_gemini() for a follow-up about one "
    "window. If the user wants something made from the video, ask which music and footage to use before building; "
    "measure_track() measures a song from a link."
)


def build_server(public_url: str, passphrase: str, store: Path = AUTH_STORE) -> MCPServer:
    public_url = public_url.rstrip("/")
    provider = PassphraseProvider(passphrase, store, public_url)
    srv = MCPServer(
        "video-bridge", instructions=INSTRUCTIONS, auth_server_provider=provider,
        # validate_token_resource off: this login server issues tokens for this one server only, and the check
        # would refuse every token from a client that doesn't send an RFC 8707 resource while logging in.
        auth=AuthSettings(issuer_url=public_url, resource_server_url=f"{public_url}/mcp",
                          client_registration_options=ClientRegistrationOptions(enabled=True),
                          revocation_options=RevocationOptions(enabled=True), validate_token_resource=False))
    srv.custom_route(LOGIN_PATH, methods=["GET", "POST"])(provider.login_page)
    for tool in (analyze, read_result, frames, ask_gemini, measure_track, doctor):
        srv.tool()(_local.explained(tool))
    return srv


def analyze(source: str, request: str = "", start: str | None = None, end: str | None = None, local: bool = False,
            moments: list[str] | None = None) -> list:
    """Watch and listen to a video. Use it on any video link (YouTube, Instagram Reel, TikTok) without being asked,
    before answering anything about the video.

    source: the video's web address. request: what the user wants, in their words. start/end: a window, as seconds
    or mm:ss (e.g. start="23:38", end="28:38"); leave out for the whole video. local: true when the user says the
    video is private or must not be uploaded (no Gemini then). moments: times the user pointed at ("the drop at
    1:12"), for frame-by-frame close-ups.

    Takes about a minute (longer for long windows). If it returns status "running", call it again with the same
    arguments to keep waiting; the work continues in between. When done, the reply holds the cue sheet and the
    overview frames; use read_result() for other files and frames() to look closer."""
    _web_link(source)
    out = json.loads(_local.analyze(source, request, start, end, local, moments))
    if out.get("status") != "ok":
        return [json.dumps(out, indent=1, ensure_ascii=False)]
    folder = Path(out["folder"])
    _local.STATE_DIR.mkdir(exist_ok=True)
    LAST_FOLDER.write_text(str(folder), encoding="utf-8")
    out.pop("read_first", None)
    out["files"] = _files(folder)
    out["how_to_read"] = ("cue_sheet.json and the overview frames follow. read_result(file) returns any other file; "
                          "frames(start, end) shows every frame of a moment.")
    blocks = [json.dumps(out, indent=1, ensure_ascii=False)]
    sheet = folder / "cue_sheet.json"
    if sheet.exists():
        blocks.append(_text_page(sheet, 0))
    blocks += [_image(p) for p in sorted((folder / "frames").glob("overview_*.jpg"))[:MAX_INLINE_SHEETS]]
    return blocks


def read_result(file: str = "", offset: int = 0, folder: str | None = None) -> list:
    """Read a file from the analysis: transcript.json, beats.json, motion.json, scenes.json, loudness.json,
    gemini_audio.json, run.json, a contact sheet image under frames/, and so on. Long files come in pages: pass
    next_offset to continue. Leave file empty to list the files. folder: defaults to the last analyze()."""
    f = _analysis_folder(folder)
    if not file:
        return [json.dumps({"folder": str(f), "files": _files(f, everything=True)}, indent=1)]
    p = (f / file).resolve()
    if f not in p.parents or not p.is_file():
        raise ValueError(f"No file {file!r} in this analysis. Call read_result() with no file to list them.")
    if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return [_image(p)]
    return [_text_page(p, offset)]


def frames(start: str, end: str, fps: float | None = None, folder: str | None = None) -> list:
    """Look closer at any moment of the analyzed video: every frame of start-end (or `fps` frames a second), as
    numbered, timestamped contact sheets. Times are in the original video's time (seconds or mm:ss). Use it
    whenever you're unsure what happens at a moment. folder: defaults to the last analyze()."""
    out = _local.frames(start, end, fps, str(_analysis_folder(folder)))
    return [_image(b.path) if isinstance(b, Image) and b.path else b for b in out]


def ask_gemini(start: str, end: str, question: str, fps: float = 24, folder: str | None = None) -> str:
    """Ask Gemini a follow-up question about one window of the analyzed video (what is seen or heard there).
    Keep windows short (a few seconds) for frame-level detail. Times in the original video's time."""
    return _local.ask_gemini(start, end, question, fps, str(_analysis_folder(folder)))


def measure_track(link: str) -> str:
    """Measure a song from a link (YouTube, SoundCloud and other sites yt-dlp supports): BPM, every beat time, the
    big hits and loudness. Use it to time something to the user's music. From chat it takes links only; the files
    it writes can be read with read_result(file, folder=<the folder it returns>)."""
    from video_bridge.download import download_audio
    from video_bridge.local.beats import measure
    _web_link(link)
    out = Path(tempfile.mkdtemp(prefix="video_bridge_track_"))
    summary = measure(download_audio(link, out / "media"), out)
    beats = json.loads((out / "beats.json").read_text(encoding="utf-8"))
    summary["beat_times"] = beats["beats"]
    summary["big_onsets"] = summary["big_onsets"][:80]
    summary["folder"] = str(out)
    return json.dumps(summary, indent=1)


def doctor(test_call: bool = False) -> str:
    """Check the setup on the PC: Python, ffmpeg, yt-dlp, the Gemini key (test_call: also a tiny Gemini request)."""
    return _local.doctor(test_call)


def _image(path) -> Image:
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return Image(path=str(path))
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    return Image(data=buf.tobytes(), format="jpeg") if ok else Image(path=str(path))


def _web_link(link: str) -> None:
    if urlparse(link).scheme not in ("http", "https"):
        raise ValueError("From the chat only web links work (a YouTube, Instagram or TikTok address). For a video "
                         "file, upload it somewhere first, or use Claude Code on the PC.")


def _analysis_folder(folder: str | None) -> Path:
    """Only Video Bridge's own folders in the temp folder can be read from chat."""
    f = folder or (LAST_FOLDER.read_text(encoding="utf-8").strip() if LAST_FOLDER.exists() else "")
    if not f:
        raise ValueError("No analyzed video yet. Call analyze() first.")
    p = Path(f).resolve()
    if p.parent != Path(tempfile.gettempdir()).resolve() or not p.name.startswith("video_bridge_") or not p.is_dir():
        raise ValueError("That isn't a Video Bridge analysis folder (or it was cleaned up). Call analyze() again.")
    return p


def _files(folder: Path, everything: bool = False) -> list[str]:
    files = [p for p in folder.rglob("*") if p.is_file() and "media" not in p.relative_to(folder).parts]
    if not everything:
        files = [p for p in files if p.parent == folder]
    return sorted(str(p.relative_to(folder)).replace("\\", "/") for p in files)


def _text_page(path: Path, offset: int) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    page = text[offset:offset + PAGE_CHARS]
    end = offset + len(page)
    more = f"; continues: read_result({path.name!r}, offset={end})" if end < len(text) else ""
    return f"{path.name} (characters {offset}-{end} of {len(text)}{more}):\n{page}"


def config() -> tuple[str, str, int]:
    """Public URL, passphrase and port from .env. Exits with a plain message if something is missing."""
    from video_bridge.gemini.client import ENV_FILE
    load_dotenv(ENV_FILE)
    public = os.environ.get("VIDEO_BRIDGE_PUBLIC_URL", "").strip().rstrip("/")
    passphrase = os.environ.get("VIDEO_BRIDGE_PASSPHRASE", "")
    if not public.startswith("https://"):
        sys.exit("Set VIDEO_BRIDGE_PUBLIC_URL in .env to the tunnel's https address (see the README).")
    if not passphrase:
        sys.exit("Set VIDEO_BRIDGE_PASSPHRASE in .env: a long passphrase you'll type once when connecting Claude.")
    return public, passphrase, int(os.environ.get("VIDEO_BRIDGE_PORT", DEFAULT_PORT))


def transport_security(public_url: str, port: int) -> TransportSecuritySettings:
    host = urlparse(public_url).netloc
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[host, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[public_url, "https://claude.ai", f"http://127.0.0.1:{port}", f"http://localhost:{port}"])


def main():
    public, passphrase, port = config()
    try:
        srv = build_server(public, passphrase)
    except ValueError as e:
        sys.exit(str(e))
    _local._tools_on_path()
    _local._clean_old_folders()
    print(f"Video Bridge for Claude chat: {public}/mcp (serving on 127.0.0.1:{port})", file=sys.stderr)
    srv.run("streamable-http", host="127.0.0.1", port=port, transport_security=transport_security(public, port))


if __name__ == "__main__":
    main()
