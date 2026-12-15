"""The phone-chat connector: OAuth login with a passphrase, tokens, and the chat versions of the tools.

The server runs for real (uvicorn on a free local port) and is driven the way claude.ai drives a custom connector:
register, authorize, passphrase page, token, then MCP calls with the bearer token."""

import asyncio
import base64
import hashlib
import json
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from video_bridge import remote, remote_auth

PUBLIC = "https://pc.example.ts.net"
PASSPHRASE = "correct horse battery staple"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _call(url, data=None, headers=None, method=None):
    """(status, headers, body) without following redirects or raising on 4xx."""
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with _opener.open(req, timeout=30) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


@pytest.fixture
def start_server(tmp_path):
    """Starts the app main() serves (address check included) on a free local port. Logins are open unless
    open_login=False; totp=True also asks for the authenticator code."""
    running = []

    def start(open_login=True, totp=False):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        store, window = tmp_path / f"auth{port}.json", tmp_path / f"open{port}.txt"
        if open_login:
            remote_auth.open_logins(window)
        app = remote.build_app(PUBLIC, PASSPHRASE, port, store, TOTP_SECRET if totp else None, window)
        uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           forwarded_allow_ips="127.0.0.1"))
        t = threading.Thread(target=uv.run, daemon=True)
        t.start()
        for _ in range(100):
            if uv.started:
                break
            time.sleep(0.05)
        running.append((uv, t))
        return {"base": f"http://127.0.0.1:{port}", "store": store, "port": port, "window": window}

    yield start
    for uv, t in running:
        uv.should_exit = True
        t.join(5)


@pytest.fixture
def server(start_server):
    return start_server()


def _register(base):
    body = json.dumps({"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none", "client_name": "test",
                       "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}).encode()
    status, _, text = _call(base + "/register", body, {"Content-Type": "application/json"})
    assert status == 201, text
    return json.loads(text)["client_id"]


def _login_page(base, client_id, verifier="v" * 50, state="xyz"):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
    status, headers, _ = _call(f"{base}/authorize?{q}")
    assert status == 302
    login = urllib.parse.urlparse(headers["Location"])
    assert f"{login.scheme}://{login.netloc}" == PUBLIC and login.path == remote_auth.LOGIN_PATH
    return urllib.parse.parse_qs(login.query)["request"][0]


def _now_code(step_offset=0):
    step = int(time.time() // remote_auth.TOTP_STEP) + step_offset
    return remote_auth.totp_code(remote_auth.totp_key(TOTP_SECRET), step)


def _log_in(base, client_id, verifier="v" * 50, code=None):
    rid = _login_page(base, client_id, verifier)
    form = {"request": rid, "passphrase": PASSPHRASE, **({"code": code} if code else {})}
    status, headers, _ = _call(base + remote_auth.LOGIN_PATH, form)
    assert status == 302
    back = urllib.parse.urlparse(headers["Location"])
    assert back._replace(query="").geturl() == REDIRECT
    q = urllib.parse.parse_qs(back.query)
    assert q["state"] == ["xyz"]
    status, _, text = _call(base + "/token", {"grant_type": "authorization_code", "code": q["code"][0],
                                              "redirect_uri": REDIRECT, "client_id": client_id,
                                              "code_verifier": verifier})
    assert status == 200, text
    return json.loads(text)


def _mcp(base, token, method, params=None, session=None, host=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session:
        headers["Mcp-Session-Id"] = session
    if host:
        headers["Host"] = host
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    status, h, text = _call(base + "/mcp", body, headers)
    data = [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]
    return status, h, (data[0] if data else (json.loads(text) if text.startswith("{") else text))


def _initialize(base, token):
    status, h, res = _mcp(base, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                      "clientInfo": {"name": "test", "version": "1"}})
    assert status == 200, res
    session = h.get("mcp-session-id")
    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
    _call(base + "/mcp", note, {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                "Authorization": f"Bearer {token}", "Mcp-Session-Id": session or "",
                                "MCP-Protocol-Version": "2025-06-18"})
    return session


def test_full_login_then_tools(server):
    base = server["base"]
    status, _, text = _call(base + "/.well-known/oauth-authorization-server")
    meta = json.loads(text)
    assert status == 200 and meta["issuer"].rstrip("/") == PUBLIC and meta["registration_endpoint"]

    status, _, _ = _mcp(base, None, "initialize")
    assert status == 401, "the MCP endpoint must need a token"

    client_id = _register(base)
    tokens = _log_in(base, client_id)
    session = _initialize(base, tokens["access_token"])
    status, _, res = _mcp(base, tokens["access_token"], "tools/list", session=session)
    assert status == 200
    assert {t["name"] for t in res["result"]["tools"]} == {"analyze", "read_result", "frames", "ask_gemini",
                                                            "measure_track", "doctor"}


def test_claude_reads_why_a_tool_refused(server):
    base = server["base"]
    token = _log_in(base, _register(base))["access_token"]
    session = _initialize(base, token)
    status, _, res = _mcp(base, token, "tools/call", {"name": "analyze", "arguments": {"source": "C:/x/video.mp4"}},
                          session=session)
    assert status == 200 and res["result"]["isError"]
    assert "only web links work" in res["result"]["content"][0]["text"]


def test_wrong_passphrase_is_refused_and_five_lock_the_login(server):
    base = server["base"]
    rid = _login_page(base, _register(base))
    for _ in range(remote_auth.MAX_FAILED):
        status, _, text = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": "guess"})
        assert status == 401 and "wrong" in text
    status, _, text = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE})
    assert status == 429, "the right passphrase must not work during the lock"


def test_code_works_once_and_needs_the_pkce_verifier(server):
    base = server["base"]
    client_id = _register(base)
    rid = _login_page(base, client_id)
    _, headers, _ = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE})
    code = urllib.parse.parse_qs(urllib.parse.urlparse(headers["Location"]).query)["code"][0]
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": client_id}
    assert _call(base + "/token", {**form, "code_verifier": "w" * 50})[0] == 400  # wrong verifier
    assert _call(base + "/token", {**form, "code_verifier": "v" * 50})[0] == 200
    assert _call(base + "/token", {**form, "code_verifier": "v" * 50})[0] == 400  # used already


def test_refresh_rotates_and_tokens_survive_a_restart(server):
    base = server["base"]
    client_id = _register(base)
    tokens = _log_in(base, client_id)
    form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
    status, _, text = _call(base + "/token", form)
    assert status == 200
    new = json.loads(text)
    assert _call(base + "/token", form)[0] == 400, "a refresh token works once"

    # A fresh provider on the same store (the server restarted) still knows the client and the new tokens.
    again = remote_auth.PassphraseProvider(PASSPHRASE, server["store"], PUBLIC)
    assert asyncio.run(again.get_client(client_id)) is not None
    assert asyncio.run(again.load_access_token(new["access_token"])) is not None
    assert asyncio.run(again.load_access_token(tokens["access_token"])) is not None  # still within its hour
    stored = server["store"].read_text()
    assert new["access_token"] not in stored and new["refresh_token"] not in stored, "tokens are stored hashed"


def test_other_hosts_are_refused(server):
    base = server["base"]
    tokens = _log_in(base, _register(base))
    status, _, _ = _mcp(base, tokens["access_token"], "initialize",
                        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
                        host="evil.example.com")
    assert status == 421


def test_short_passphrase_is_refused(tmp_path):
    with pytest.raises(ValueError):
        remote_auth.PassphraseProvider("short", tmp_path / "a.json", PUBLIC)


# ---- login hardening: closed logins, authenticator code, Anthropic's addresses only ----

def test_totp_matches_the_rfc_6238_test_vectors():
    key = b"12345678901234567890"  # RFC 6238 appendix B, SHA-1
    for t, want in ((59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"), (2000000000, "69279037")):
        assert remote_auth.totp_code(key, t // 30, digits=8) == want
    assert remote_auth.totp_key(TOTP_SECRET) == base64.b32decode(TOTP_SECRET)
    for bad in ("not base32!", "ABCD"):
        with pytest.raises(ValueError):
            remote_auth.totp_key(bad)


def test_login_needs_the_authenticator_code_and_each_code_works_once(start_server):
    srv = start_server(totp=True)
    base = srv["base"]
    client_id = _register(base)
    rid = _login_page(base, client_id)
    status, _, text = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE})
    assert status == 401 and "code is wrong" in text, "the passphrase alone isn't enough"
    wrong = str((int(_now_code()) + 1) % 1_000_000).zfill(6)
    assert _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE, "code": wrong})[0] == 401
    code = _now_code()
    assert _call(base + remote_auth.LOGIN_PATH,
                 {"request": rid, "passphrase": "wrong passphrase!", "code": code})[0] == 401
    status, headers, _ = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE, "code": code})
    assert status == 302 and "code=" in headers["Location"]

    # A second login with the same code (someone who watched it being typed) is refused.
    remote_auth.open_logins(srv["window"])
    rid = _login_page(base, _register(base))
    assert _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE, "code": code})[0] == 401
    assert "code" in _call(f"{base}{remote_auth.LOGIN_PATH}?request={rid}")[2], "the page asks for the code"


def test_new_logins_are_closed_unless_opened_and_close_after_one(start_server):
    srv = start_server(open_login=False)
    base = srv["base"]
    body = json.dumps({"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"}).encode()
    status, _, text = _call(base + "/register", body, {"Content-Type": "application/json"})
    assert status == 400 and "open-login" in text, "nobody can register while logins are closed"

    remote_auth.open_logins(srv["window"], minutes=5)
    client_id = _register(base)
    tokens = _log_in(base, client_id)
    assert not srv["window"].exists(), "one successful login closes the window"
    status, _, _ = _call(base + "/register", body, {"Content-Type": "application/json"})
    assert status == 400
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 50).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": "s"})
    status, headers, _ = _call(f"{base}/authorize?{q}")
    assert status == 302 and "error=access_denied" in headers["Location"], "no passphrase page while closed"
    assert _call(f"{base}{remote_auth.LOGIN_PATH}?request=x")[0] == 403

    # Already connected clients keep working: tool calls and the hourly token refresh.
    _initialize(base, tokens["access_token"])
    status, _, _ = _call(base + "/token", {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                                           "client_id": client_id})
    assert status == 200

    remote_auth.open_logins(srv["window"], minutes=-1)  # a window that already ended
    assert _call(base + "/register", body, {"Content-Type": "application/json"})[0] == 400


def _from(ip, extra=None):
    return {"X-Forwarded-For": ip, **(extra or {})}


def test_only_anthropic_addresses_reach_tools_and_tokens(server):
    base = server["base"]
    outsider, anthropic = "203.0.113.9", "160.79.106.179"
    mcp_headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode()
    assert _call(base + "/mcp", init, _from(outsider, mcp_headers))[0] == 403
    assert _call(base + "/token", {"grant_type": "refresh_token", "refresh_token": "x"}, _from(outsider))[0] == 403
    assert _call(base + "/register", b"{}", _from(outsider, {"Content-Type": "application/json"}))[0] == 403
    # Claiming to be Anthropic doesn't help: the address the tunnel adds last is the one that counts.
    assert _call(base + "/mcp", init, _from(f"{anthropic}, {outsider}", mcp_headers))[0] == 403
    # From Anthropic's range the request gets through to the login check (401: no token yet).
    assert _call(base + "/mcp", init, _from(anthropic, mcp_headers))[0] == 401
    assert _call(base + "/mcp", init, _from("153.61.216.4", mcp_headers))[0] == 401
    # The browser's pages stay open to everyone.
    assert _call(base + "/.well-known/oauth-authorization-server", headers=_from(outsider))[0] == 200
    client_id = _register(base)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 50).digest()).rstrip(b"=").decode()
    q = urllib.parse.urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": "s"})
    status, headers, _ = _call(f"{base}/authorize?{q}", headers=_from(outsider))
    assert status == 302 and remote_auth.LOGIN_PATH in headers["Location"]


@pytest.mark.parametrize("raw, want", [("", remote.ANTHROPIC_IPS), ("any", None), ("10.0.0.0/8, 1.2.3.4/32", ("10.0.0.0/8", "1.2.3.4/32"))])
def test_allowed_addresses_from_env(monkeypatch, raw, want):
    monkeypatch.setenv("VIDEO_BRIDGE_ALLOWED_IPS", raw)
    assert remote.allowed_networks() == want
    gate = remote.OnlyFrom(None, want)
    assert gate.allows("127.0.0.1") and gate.allows("::1")
    assert gate.allows("203.0.113.9") == (want is None)


def test_setting_the_totp_secret_keeps_the_rest_of_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=abc\n# VIDEO_BRIDGE_TOTP_SECRET=example\nVIDEO_BRIDGE_TOTP_SECRET=OLD\n")
    remote._set_env_line(env, "VIDEO_BRIDGE_TOTP_SECRET", "NEW")
    assert env.read_text() == "GEMINI_API_KEY=abc\n# VIDEO_BRIDGE_TOTP_SECRET=example\nVIDEO_BRIDGE_TOTP_SECRET=NEW\n"
    remote._set_env_line(env, "OTHER", "1")
    assert env.read_text().endswith("OTHER=1\n")


# ---- the chat versions of the tools ----

@pytest.fixture
def analysis(monkeypatch, tmp_path):
    """A fake finished analysis folder in the temp folder, and analyze() answering with it."""
    folder = Path(tempfile.mkdtemp(prefix="video_bridge_"))
    (folder / "cue_sheet.json").write_text(json.dumps({"summary": {"audio": "a kick"}, "cues": []}), encoding="utf-8")
    (folder / "run.json").write_text("{}", encoding="utf-8")
    (folder / "transcript.json").write_text("x" * (remote.PAGE_CHARS + 10), encoding="utf-8")
    (folder / "frames").mkdir()
    import cv2
    import numpy as np
    cv2.imwrite(str(folder / "frames" / "overview_001.jpg"), np.zeros((8, 8, 3), np.uint8))
    monkeypatch.setattr(remote, "LAST_FOLDER", tmp_path / "last.txt")
    monkeypatch.setattr(remote._local, "analyze", lambda *a: json.dumps(
        {"status": "ok", "folder": str(folder), "read_first": ["x"], "bpm": 120}))
    yield folder
    import shutil
    shutil.rmtree(folder, ignore_errors=True)


def test_analyze_returns_the_cue_sheet_and_frames_inline(analysis):
    blocks = remote.analyze("https://www.instagram.com/reel/abc/")
    head = json.loads(blocks[0])
    assert head["status"] == "ok" and "read_first" not in head and "transcript.json" in head["files"]
    assert blocks[1].startswith("cue_sheet.json") and "a kick" in blocks[1]
    assert isinstance(blocks[2], remote.Image)
    assert remote.LAST_FOLDER.read_text() == str(analysis)


def test_read_result_pages_and_stays_in_the_folder(analysis):
    remote.analyze("https://youtu.be/x")
    first = remote.read_result("transcript.json")[0]
    assert f"offset={remote.PAGE_CHARS}" in first
    rest = remote.read_result("transcript.json", offset=remote.PAGE_CHARS)[0]
    assert rest.endswith("x" * 10) and "continues" not in rest
    assert isinstance(remote.read_result("frames/overview_001.jpg")[0], remote.Image)
    assert "transcript.json" in remote.read_result()[0]
    for bad in ("../run.json", "..\\..\\secret.txt", "C:/Windows/win.ini"):
        with pytest.raises(ValueError):
            remote.read_result(bad)


@pytest.mark.parametrize("folder", ["C:/Windows", str(Path.home()), tempfile.gettempdir()])
def test_only_analysis_folders_can_be_read(folder):
    with pytest.raises(ValueError):
        remote.read_result("x.json", folder=folder)


@pytest.mark.parametrize("link", ["C:/Users/me/video.mp4", "file:///C:/x.mp4", "video.mp4", "ftp://x/y.mp4"])
def test_chat_takes_web_links_only(link):
    with pytest.raises(ValueError):
        remote.analyze(link)
    with pytest.raises(ValueError):
        remote.measure_track(link)
