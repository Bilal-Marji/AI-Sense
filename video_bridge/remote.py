"""The tools over HTTPS, for the Claude chat on the phone (a claude.ai custom connector).

Runs on the PC next to the stdio server and does the same work. Differences, because chat Claude can't open files
on the PC: results come back in the replies (cue sheet and overview frames inline, read_result for the rest), and
measure_track takes a song link. It is also narrower on purpose: web links only, and it reads analysis folders only.
Reached through a tunnel (Tailscale Funnel) at VIDEO_BRIDGE_PUBLIC_URL, behind an OAuth login with a passphrase and
an authenticator code. New logins are closed unless opened on the PC (open-login), and everything except the login
page answers only Anthropic's published addresses (claude.ai's servers make the tool calls, not the phone).
"""

import argparse
import ipaddress
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlparse

from dotenv import load_dotenv
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

from video_bridge import mcp_server as _local
from video_bridge.remote_auth import (LOGIN_PATH, OPEN_LOGIN_MIN, PassphraseProvider, logins_open_until, open_logins,
                                      totp_code, totp_key, TOTP_STEP)

DEFAULT_PORT = 8765
AUTH_STORE = _local.STATE_DIR / "remote_auth.json"
LOGIN_WINDOW = _local.STATE_DIR / "remote_login_open.txt"
# Anthropic's outbound addresses: claude.ai calls connectors from these (https://platform.claude.com/docs/en/api/
# ip-addresses, read 2026-12-15). VIDEO_BRIDGE_ALLOWED_IPS overrides them (comma-separated; "any" turns it off).
ANTHROPIC_IPS = ("160.79.104.0/21", "153.61.208.0/20")
# The browser, not claude.ai, opens these: the login page, and the metadata anyone may read.
BROWSER_PATHS = ("/authorize", LOGIN_PATH, "/.well-known/", "/favicon.ico")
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


def build_server(public_url: str, passphrase: str, store: Path = AUTH_STORE, totp_secret: str | None = None,
                 login_window: Path | None = LOGIN_WINDOW) -> MCPServer:
    public_url = public_url.rstrip("/")
    provider = PassphraseProvider(passphrase, store, public_url, totp_secret, login_window)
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


def build_app(public_url: str, passphrase: str, port: int, store: Path = AUTH_STORE, totp_secret: str | None = None,
              login_window: Path | None = LOGIN_WINDOW, allowed=ANTHROPIC_IPS):
    """The ASGI app main() serves: the MCP server behind the Host check, the login, and the address check."""
    srv = build_server(public_url, passphrase, store, totp_secret, login_window)
    app = srv.streamable_http_app(transport_security=transport_security(public_url, port))
    return OnlyFrom(app, allowed)


class OnlyFrom:
    """Answers tool calls, registration and tokens only from the given networks (and this PC itself). The login
    page stays open to any browser, since the user's phone or PC opens it.

    The client address is the one uvicorn takes from X-Forwarded-For when the request comes through the local
    tunnel (Tailscale's proxy on 127.0.0.1): the rightmost address it didn't add itself, so a visitor can't
    claim to be Anthropic by sending their own X-Forwarded-For."""

    def __init__(self, app, networks=ANTHROPIC_IPS):
        self.app = app
        self.networks = None if networks is None else [ipaddress.ip_network(n.strip()) for n in networks]

    def allows(self, host: str) -> bool:
        if self.networks is None:
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_loopback or any(ip in n for n in self.networks if n.version == ip.version)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].startswith(BROWSER_PATHS):
            host = (scope.get("client") or ("",))[0]
            if not self.allows(host):
                await PlainTextResponse("Not available from this address.", status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def allowed_networks():
    raw = os.environ.get("VIDEO_BRIDGE_ALLOWED_IPS", "").strip()
    if raw.lower() == "any":
        return None
    return tuple(n.strip() for n in raw.split(",") if n.strip()) if raw else ANTHROPIC_IPS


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
        if f in p.parents and (f / "media_removed.txt").exists() and p.relative_to(f).parts[0] in ("frames", "media"):
            raise ValueError(_local.MEDIA_GONE)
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
    try:
        summary = measure(download_audio(link, out / "media"), out)
    finally:
        shutil.rmtree(out / "media", ignore_errors=True)  # the song itself isn't needed once it's measured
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
    _local.mark_used(p)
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


def serve():
    import uvicorn
    public, passphrase, port = config()
    totp = os.environ.get("VIDEO_BRIDGE_TOTP_SECRET", "").strip() or None
    try:
        app = build_app(public, passphrase, port, totp_secret=totp, allowed=allowed_networks())
    except ValueError as e:
        sys.exit(str(e))
    _local._tools_on_path()
    _local.start_cleaner()
    until = logins_open_until(LOGIN_WINDOW)
    nets = allowed_networks()
    print(f"Video Bridge for Claude chat: {public}/mcp (serving on 127.0.0.1:{port})\n"
          f"  authenticator code: {'on' if totp else 'OFF (set it up with: video-bridge-remote setup-2fa)'}\n"
          f"  new logins: {time.strftime('open until %H:%M', time.localtime(until)) if until else 'closed'}"
          f" (open them with: video-bridge-remote open-login)\n"
          f"  tool calls answered from: {'anywhere' if nets is None else ', '.join(nets)}", file=sys.stderr)
    # forwarded_allow_ips: only the local tunnel (Tailscale's proxy) may say who the visitor is (X-Forwarded-For).
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, forwarded_allow_ips="127.0.0.1")).run()


def setup_2fa(replace: bool = False, terminal: bool = False, show_secret: bool = False) -> None:
    """Make an authenticator-app secret, save it in .env and show it as a QR code. Run it yourself in a terminal:
    the secret is never printed unless --show-secret is given."""
    import base64
    import secrets as _secrets
    import segno
    from video_bridge.gemini.client import ENV_FILE
    load_dotenv(ENV_FILE)
    if os.environ.get("VIDEO_BRIDGE_TOTP_SECRET", "").strip() and not replace:
        sys.exit("An authenticator secret is already set in .env. To make a new one (the old one stops working): "
                 "video-bridge-remote setup-2fa --replace")
    secret = base64.b32encode(_secrets.token_bytes(20)).decode().rstrip("=")
    _set_env_line(ENV_FILE, "VIDEO_BRIDGE_TOTP_SECRET", secret)
    host = urlparse(os.environ.get("VIDEO_BRIDGE_PUBLIC_URL", "")).hostname or "PC"
    uri = (f"otpauth://totp/{quote('Video Bridge')}:{quote(host.split('.')[0])}?secret={secret}"
           f"&issuer={quote('Video Bridge')}&period={TOTP_STEP}&digits=6&algorithm=SHA1")
    qr = segno.make(uri, error="m")
    print("Saved a new authenticator secret in .env. Scan this QR code with your authenticator app "
          "(Google Authenticator, Microsoft Authenticator, 2FAS, Aegis, ...).")
    shown = None
    if terminal or sys.platform != "win32":
        qr.terminal(compact=True)
    else:
        shown = Path(tempfile.mkdtemp(prefix="vb2fa_")) / "video-bridge-2fa.png"
        qr.save(str(shown), scale=8, border=4)
        os.startfile(shown)  # opens in the photo viewer; deleted below once the code checks out
    if show_secret:
        print(f"Secret (type it into the app if you can't scan): {secret}")
    key = totp_key(secret)
    try:
        for _ in range(3):
            given = "".join(c for c in input("Type the 6-digit code your app shows now: ") if c.isdigit())
            step = int(time.time() // TOTP_STEP)
            if any(given == totp_code(key, s) for s in (step - 1, step, step + 1)):
                print("That code is right: the app is set up. Restart the server so it asks for codes.")
                return
            print("That code doesn't match. Check the phone's clock is set automatically, then try the next code.")
        print("Still no match. The secret is saved anyway; run setup-2fa --replace to start over.")
    finally:
        if shown:
            shutil.rmtree(shown.parent, ignore_errors=True)


def _set_env_line(env: Path, name: str, value: str) -> None:
    """Set NAME=value in .env, replacing an existing line (commented-out examples stay as they are)."""
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    new = f"{name}={value}"
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == name:
            lines[i] = new
            break
    else:
        lines.append(new)
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    p = argparse.ArgumentParser(prog="video-bridge-remote", description="Video Bridge for the Claude chat on your phone.")
    sub = p.add_subparsers(dest="cmd")
    o = sub.add_parser("open-login", help="allow a new login (connecting Claude) for a few minutes")
    o.add_argument("minutes", nargs="?", type=float, default=OPEN_LOGIN_MIN)
    sub.add_parser("close-login", help="close new logins now")
    t = sub.add_parser("setup-2fa", help="set up the authenticator-app code (run it yourself in a terminal)")
    t.add_argument("--replace", action="store_true", help="make a new secret; the old one stops working")
    t.add_argument("--terminal", action="store_true", help="draw the QR code in the terminal instead of a window")
    t.add_argument("--show-secret", action="store_true", help="also print the secret, to type in by hand")
    args = p.parse_args(argv)
    if args.cmd == "open-login":
        until = open_logins(LOGIN_WINDOW, args.minutes)
        print(time.strftime("New logins are open until %H:%M, or until one login succeeds. In claude.ai: Settings > "
                            "Connectors > the Video Bridge connector > Connect.", time.localtime(until)))
    elif args.cmd == "close-login":
        LOGIN_WINDOW.unlink(missing_ok=True)
        print("New logins are closed.")
    elif args.cmd == "setup-2fa":
        setup_2fa(args.replace, args.terminal, args.show_secret)
    else:
        serve()


if __name__ == "__main__":
    main()
