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


@pytest.fixture
def server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    store = tmp_path / "auth.json"
    srv = remote.build_server(PUBLIC, PASSPHRASE, store)
    app = srv.streamable_http_app(transport_security=remote.transport_security(PUBLIC, port))
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=uv.run, daemon=True)
    t.start()
    for _ in range(100):
        if uv.started:
            break
        time.sleep(0.05)
    yield {"base": f"http://127.0.0.1:{port}", "store": store, "port": port}
    uv.should_exit = True
    t.join(5)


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


def _log_in(base, client_id, verifier="v" * 50):
    rid = _login_page(base, client_id, verifier)
    status, headers, _ = _call(base + remote_auth.LOGIN_PATH, {"request": rid, "passphrase": PASSPHRASE})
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
