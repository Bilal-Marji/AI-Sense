"""Login for the phone-chat connector.

claude.ai connectors log in with OAuth (with dynamic client registration). The MCP SDK runs the protocol: metadata,
/register, /authorize, /token, PKCE and redirect checks. This provider stores the clients and tokens, and its
authorize step sends the browser to a small page here that asks for VIDEO_BRIDGE_PASSPHRASE from .env.
"""

import hashlib
import hmac
import html
import json
import secrets
import threading
import time
from pathlib import Path

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams,
                                      OAuthAuthorizationServerProvider, RefreshToken, TokenError,
                                      construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

LOGIN_PATH = "/login"
ACCESS_TOKEN_S = 3600
REFRESH_TOKEN_S = 90 * 24 * 3600
CODE_S = 300
PENDING_S = 600
# Wrong passphrases: after this many in LOCK_S, every login is refused until the oldest ages out. The lock is
# global, not per address: behind the tunnel every visitor looks the same.
MAX_FAILED = 5
LOCK_S = 900
MIN_PASSPHRASE = 12
MAX_CLIENTS = 50


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class PassphraseProvider(OAuthAuthorizationServerProvider):
    def __init__(self, passphrase: str, store: Path, public_url: str):
        if len(passphrase) < MIN_PASSPHRASE:
            raise ValueError(f"VIDEO_BRIDGE_PASSPHRASE must be at least {MIN_PASSPHRASE} characters.")
        self.passphrase = passphrase
        self.store = Path(store)
        self.public_url = public_url.rstrip("/")
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, AuthorizationParams, float]] = {}  # login page request -> details
        self._codes: dict[str, AuthorizationCode] = {}
        self._failed: list[float] = []
        self._data = self._load()

    # ---- storage: clients, and hashed tokens, survive a restart so the phone stays logged in ----

    def _load(self) -> dict:
        try:
            data = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {k: data.get(k, {}) for k in ("clients", "access", "refresh")}

    def _save(self) -> None:
        now = time.time()
        for kind in ("access", "refresh"):
            self._data[kind] = {h: t for h, t in self._data[kind].items() if t["expires_at"] > now}
        self.store.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
        tmp.replace(self.store)

    # ---- clients ----

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self._data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self._lock:
            clients = self._data["clients"]
            clients[client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
            while len(clients) > MAX_CLIENTS:
                clients.pop(next(iter(clients)))
            self._save()

    # ---- authorize: hand the browser to the passphrase page ----

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        with self._lock:
            now = time.time()
            for rid in [r for r, (_, _, t) in self._pending.items() if now - t > PENDING_S]:
                del self._pending[rid]
            rid = secrets.token_urlsafe(24)
            self._pending[rid] = (client.client_id, params, now)
        return f"{self.public_url}{LOGIN_PATH}?request={rid}"

    def locked(self) -> bool:
        now = time.time()
        self._failed = [t for t in self._failed if now - t < LOCK_S]
        return len(self._failed) >= MAX_FAILED

    async def login_page(self, request: Request) -> Response:
        """GET shows the form; POST checks the passphrase and sends the browser back to Claude with a code."""
        if request.method == "GET":
            rid = request.query_params.get("request", "")
            if rid not in self._pending:
                return _page("This login link has expired. Start again from Claude's connector settings.", status=400)
            return _page(form=rid)
        form = await request.form()
        rid, given = str(form.get("request", "")), str(form.get("passphrase", ""))
        with self._lock:
            if self.locked():
                return _page("Too many wrong passphrases. Wait 15 minutes, then try again.", status=429)
            pending = self._pending.get(rid)
            if pending is None or time.time() - pending[2] > PENDING_S:
                return _page("This login link has expired. Start again from Claude's connector settings.", status=400)
            if not hmac.compare_digest(given.encode(), self.passphrase.encode()):
                self._failed.append(time.time())
                return _page(form=rid, error="That passphrase is wrong.", status=401)
            del self._pending[rid]
            self._failed.clear()
            client_id, params, _ = pending
            code = AuthorizationCode(
                code=secrets.token_urlsafe(32), scopes=params.scopes or [], expires_at=time.time() + CODE_S,
                client_id=client_id, code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource)
            self._codes[code.code] = code
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state),
                                status_code=302)

    # ---- codes and tokens ----

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        code = self._codes.get(authorization_code)
        return code if code and code.client_id == client.client_id else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        with self._lock:
            if self._codes.pop(authorization_code.code, None) is None:
                raise TokenError("invalid_grant", "authorization code already used")
            return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        t = self._data["refresh"].get(_hash(refresh_token))
        if not t or t["client_id"] != client.client_id or t["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=t["client_id"], scopes=t["scopes"],
                            expires_at=int(t["expires_at"]), resource=t.get("resource"))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        with self._lock:
            if self._data["refresh"].pop(_hash(refresh_token.token), None) is None:  # rotate: each one works once
                raise TokenError("invalid_grant", "refresh token already used")
            return self._issue(client.client_id, scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        t = self._data["access"].get(_hash(token))
        if not t or t["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=t["client_id"], scopes=t["scopes"],
                           expires_at=int(t["expires_at"]), resource=t.get("resource"))

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._lock:
            for kind in ("access", "refresh"):
                self._data[kind].pop(_hash(token.token), None)
            self._save()

    async def exchange_identity_assertion(self, client, params) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "identity assertions aren't supported")

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        """Call with self._lock held."""
        access, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), time.time()
        base = {"client_id": client_id, "scopes": list(scopes), "resource": resource}
        self._data["access"][_hash(access)] = {**base, "expires_at": now + ACCESS_TOKEN_S}
        self._data["refresh"][_hash(refresh)] = {**base, "expires_at": now + REFRESH_TOKEN_S}
        self._save()
        return OAuthToken(access_token=access, expires_in=ACCESS_TOKEN_S, refresh_token=refresh,
                          scope=" ".join(scopes) or None)


def _page(message: str = "", form: str | None = None, error: str = "", status: int = 200) -> HTMLResponse:
    body = f"<p>{html.escape(message)}</p>" if message else ""
    if form is not None:
        body += (
            f'<p>Claude is asking to use Video Bridge on your PC. Enter the passphrase you put in the .env file '
            f'(VIDEO_BRIDGE_PASSPHRASE).</p>'
            f'{f"<p class=err>{html.escape(error)}</p>" if error else ""}'
            f'<form method="post" action="{LOGIN_PATH}">'
            f'<input type="hidden" name="request" value="{html.escape(form)}">'
            f'<input type="password" name="passphrase" autocomplete="current-password" autofocus required>'
            f'<button type="submit">Allow</button></form>')
    return HTMLResponse(
        "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>Video Bridge login</title><style>body{font:16px system-ui;max-width:28em;margin:3em auto;"
        "padding:0 1em}input,button{font:inherit;padding:.6em;margin:.3em 0;width:100%;box-sizing:border-box}"
        ".err{color:#b00020}</style></head><body><h1>Video Bridge</h1>" + body + "</body></html>",
        status_code=status, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})
