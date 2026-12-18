"""Owner sign-in through an identity provider (OIDC_*): consent page -> provider -> callback -> code -> token, against a fake
provider that signs real ID tokens. The refusals matter most: wrong person, wrong browser, forged or replayed tokens."""
import base64
import contextlib
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from icloud_mcp import auth, oidc
from icloud_mcp.config import Settings
from icloud_mcp.server import create_server

BASE = "https://mcp.example.com"
ISSUER = "https://id.example.org/application/o/icloud/"
CLIENT_ID = "icloud-mcp-client"
PASSWORD = "correct-horse-battery"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
OWNER = "owner-subject-1"
CONSENT = "__Host-icloud_mcp_consent"


class FakeProvider:
    """An identity provider reduced to what the server calls: discovery, keys and the token endpoint."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.metadata_issuer = ISSUER
        self.claims: dict = {"sub": OWNER, "email": "Owner@Example.org", "email_verified": True}
        self.alg = "RS256"
        self.sign_with = None          # another key to sign with (a forged token)
        self.nonce_override = None
        self.audience = CLIENT_ID
        self.token_status = 200
        self.token_requests: list[dict] = []
        self.nonces: dict[str, str] = {}      # code -> nonce the browser was sent with

    def jwks(self) -> dict:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def login(self, authorize_url: str) -> tuple[str, str]:
        """What the provider does after the owner signs in: returns (code, state) for the callback."""
        q = parse_qs(urlsplit(authorize_url).query)
        assert q["client_id"] == [CLIENT_ID] and q["redirect_uri"] == [BASE + oidc.CALLBACK_PATH]
        assert q["response_type"] == ["code"] and q["code_challenge_method"] == ["S256"] and "openid" in q["scope"][0].split()
        code = secrets.token_urlsafe(16)
        self.nonces[code] = q["nonce"][0]
        self.challenges = getattr(self, "challenges", {})
        self.challenges[code] = q["code_challenge"][0]
        return code, q["state"][0]

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={
                "issuer": self.metadata_issuer, "authorization_endpoint": "https://id.example.org/application/o/authorize/",
                "token_endpoint": "https://id.example.org/application/o/token/", "jwks_uri": ISSUER + "jwks/",
                "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"]})
        if path.endswith("/jwks/"):
            return httpx.Response(200, json=self.jwks())
        if path.endswith("/token/"):
            form = dict(parse_qs(request.content.decode()))
            self.token_requests.append({k: v[0] for k, v in form.items()})
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            code = form["code"][0]
            verifier = form["code_verifier"][0]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            assert challenge == self.challenges[code], "the server must send the verifier of this sign-in"
            now = int(time.time())
            payload = {"iss": ISSUER, "aud": self.audience, "iat": now, "exp": now + 300,
                       "nonce": self.nonce_override or self.nonces[code], **self.claims}
            if self.alg == "HS256":
                token = jwt.encode(payload, "a-shared-secret-of-enough-length-for-hs256", algorithm="HS256", headers={"kid": self.kid})
            else:
                token = jwt.encode(payload, self.sign_with or self.key, algorithm=self.alg, headers={"kid": self.kid})
            return httpx.Response(200, json={"access_token": "unused", "token_type": "Bearer", "id_token": token})
        return httpx.Response(404)


@pytest.fixture
def idp(monkeypatch):
    fake = FakeProvider()
    monkeypatch.setattr(oidc, "_transport", httpx.MockTransport(fake.handler))
    return fake


def make_app(tmp_path, monkeypatch, **extra):
    env = dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", MCP_PUBLIC_URL=BASE,
               MCP_OWNER_PASSWORD=PASSWORD, DATA_DIR=str(tmp_path), OIDC_ISSUER=ISSUER, OIDC_CLIENT_ID=CLIENT_ID,
               OIDC_OWNER=OWNER, OIDC_NAME="Example ID")
    env.update(extra)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    s = Settings.from_env()
    s.validate_for_server()
    mcp, provider = create_server(s)
    return mcp.streamable_http_app(host="0.0.0.0"), provider, s


@pytest.fixture
def app(tmp_path, monkeypatch, idp):
    return make_app(tmp_path, monkeypatch)


@contextlib.asynccontextmanager
async def client_for(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, follow_redirects=False) as c:
            yield c


def pkce():
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


async def start(c, challenge="x" * 43):
    """Register a client and open its consent page. Returns (client_id, pid, page)."""
    reg = await c.post("/register", json={"client_name": "Claude", "redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none",
                                          "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
    cid = reg.json()["client_id"]
    r = await c.get("/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT,
                                          "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz", "scope": "icloud"})
    pid = parse_qs(urlsplit(r.headers["location"]).query)["p"][0]
    return cid, pid, await c.get(r.headers["location"])


def set_cookies(r) -> dict[str, str]:
    """Set-Cookie headers of a response by cookie name (the whole header, to check its attributes)."""
    return {h.split("=", 1)[0]: h for h in r.headers.get_list("set-cookie")}


async def press(c, pid, **form):
    """Load the consent page like a browser and post its form: the hidden value and the cookie it was rendered with."""
    c.cookies.clear()
    page = await c.get("/login", params={"p": pid})
    consent = set_cookies(page)[CONSENT]
    assert "HttpOnly" in consent and "Secure" in consent and "SameSite=Strict" in consent and "Path=/;" in consent
    token = page.text.split('name="t" value="')[1].split('"')[0]
    assert consent.split(";")[0] == f"{CONSENT}={token}"
    c.cookies.clear()
    return await c.post("/login", data={"p": pid, "t": token, "action": "sso", **form}, headers={"Cookie": f"{CONSENT}={token}"})


async def to_provider(c, pid):
    """Press 'Approve with ...': the redirect to the provider and the browser cookie that came with it."""
    r = await press(c, pid)
    assert r.status_code == 303, r.text
    cookie = set_cookies(r)[oidc.COOKIE]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Lax" in cookie and f"Path={oidc.CALLBACK_PATH}" in cookie
    assert "Max-Age=0" in set_cookies(r)[CONSENT]
    return r.headers["location"], cookie.split(";")[0].split("=", 1)[1]


async def callback(c, code, state, cookie):
    c.cookies.clear()
    headers = {"Cookie": f"{oidc.COOKIE}={cookie}"} if cookie else {}
    return await c.get(oidc.CALLBACK_PATH, params={"code": code, "state": state}, headers=headers)


async def test_owner_signs_in_and_the_client_gets_tokens(app, idp):
    a, provider, _ = app
    async with client_for(a) as c:
        verifier, challenge = pkce()
        cid, pid, page = await start(c, challenge)
        assert "Approve with Example ID" in page.text and 'type="password"' not in page.text and "Owner password" not in page.text
        url, cookie = await to_provider(c, pid)
        assert url.startswith("https://id.example.org/application/o/authorize/?")
        code, state = idp.login(url)
        done = await callback(c, code, state, cookie)
        assert done.status_code == 302, done.text
        loc = urlsplit(done.headers["location"])
        assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT and parse_qs(loc.query)["state"] == ["xyz"]
        assert "Max-Age=0" in set_cookies(done)[oidc.COOKIE]
        sent = idp.token_requests[-1]
        assert sent["grant_type"] == "authorization_code" and sent["redirect_uri"] == BASE + oidc.CALLBACK_PATH
        assert "client_secret" not in sent                         # no secret configured: a public client with PKCE
        r = await c.post("/token", data={"grant_type": "authorization_code", "code": parse_qs(loc.query)["code"][0],
                                         "redirect_uri": REDIRECT, "client_id": cid, "code_verifier": verifier})
        assert r.status_code == 200, r.text
        h = {"Authorization": f"Bearer {r.json()['access_token']}", "Accept": "application/json, text/event-stream"}
        init = await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
        assert init.status_code == 200, init.text
        # the same callback a second time approves nothing
        again = await callback(c, code, state, cookie)
        assert again.status_code == 400 and "location" not in again.headers


async def test_the_owner_password_no_longer_approves(app, idp):
    a, provider, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        r = await press(c, pid, password=PASSWORD, action="approve")
        assert r.status_code == 303 and r.headers["location"].startswith("https://id.example.org/")   # sent to sign in instead
        assert not provider.codes


async def test_another_site_cannot_press_the_button(app, idp):
    """With a session at the provider, a forged post would approve a client the owner never saw. The form only counts when
    it carries the value of the page this browser was shown."""
    a, provider, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        page = await c.get("/login", params={"p": pid})                      # the attacker reads their own copy of the page
        token = page.text.split('name="t" value="')[1].split('"')[0]
        c.cookies.clear()
        for data, headers in (
            ({"p": pid, "action": "sso"}, {}),                                                    # no value at all
            ({"p": pid, "action": "sso", "t": token}, {}),                                        # their value, the owner's browser has no cookie
            ({"p": pid, "action": "sso", "t": token}, {"Cookie": f"{CONSENT}=something-else"}),   # or another page's cookie
            ({"p": pid, "action": "sso", "t": token}, {"Cookie": f"{CONSENT}={token}", "Sec-Fetch-Site": "cross-site"}),
        ):
            r = await c.post("/login", data=data, headers=headers)
            assert r.status_code == 403 and "location" not in r.headers, (data, headers)
            c.cookies.clear()
        assert not provider.codes and oidc.COOKIE not in set_cookies(r)


async def test_someone_else_with_an_account_is_refused(app, idp):
    a, provider, _ = app
    idp.claims = {"sub": "another-person", "email": "other@example.org"}
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        r = await callback(c, *idp.login(url), cookie)
        assert r.status_code == 403 and "not the owner" in r.text and "location" not in r.headers
        assert not provider.codes and pid not in provider.pending and len(provider.failures) == 1


async def test_another_browser_cannot_finish_the_sign_in(app, idp):
    a, provider, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        code, state = idp.login(url)
        for wrong in ("", "not-the-cookie"):
            url, cookie = await to_provider(c, pid)
            code, state = idp.login(url)
            r = await callback(c, code, state, wrong)
            assert r.status_code == 400 and "location" not in r.headers
        assert not provider.codes and not idp.token_requests      # refused before anything was asked of the provider


async def test_unknown_state_is_refused(app, idp):
    a, provider, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        _, cookie = await to_provider(c, pid)
        r = await callback(c, "some-code", "made-up-state", cookie)
        assert r.status_code == 400 and not provider.codes


@pytest.mark.parametrize("tamper", ["other_key", "nonce", "audience", "hs256", "expired", "issuer_in_token"])
async def test_forged_or_misdirected_tokens_are_refused(app, idp, tamper):
    a, provider, _ = app
    if tamper == "other_key":
        idp.sign_with = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    elif tamper == "nonce":
        idp.nonce_override = "a-nonce-from-another-sign-in"
    elif tamper == "audience":
        idp.audience = "some-other-client"
    elif tamper == "hs256":
        idp.alg = "HS256"
    elif tamper == "expired":
        idp.claims = {**idp.claims, "exp": int(time.time()) - 3600}
    elif tamper == "issuer_in_token":
        idp.claims = {**idp.claims, "iss": "https://elsewhere.example.net/"}
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        r = await callback(c, *idp.login(url), cookie)
        assert r.status_code == 400 and "location" not in r.headers
        assert not provider.codes


async def test_cancelling_at_the_provider_keeps_the_request_open(app, idp):
    a, provider, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        state = parse_qs(urlsplit(url).query)["state"][0]
        c.cookies.clear()
        r = await c.get(oidc.CALLBACK_PATH, params={"error": "access_denied", "state": state}, headers={"Cookie": f"{oidc.COOKIE}={cookie}"})
        assert r.status_code == 400 and "Sign-in was not completed" in r.text and "Approve with Example ID" in r.text
        assert pid in provider.pending
        url, cookie = await to_provider(c, pid)                     # and trying again works
        assert (await callback(c, *idp.login(url), cookie)).status_code == 302


async def test_deny_still_works(app, idp):
    a, _, _ = app
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        d = await c.post("/login", data={"p": pid, "action": "deny"})
        assert d.status_code == 302 and "error=access_denied" in d.headers["location"]


async def test_a_provider_that_names_another_issuer_is_not_used(app, idp):
    a, provider, _ = app
    idp.metadata_issuer = "https://elsewhere.example.net/"
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        r = await press(c, pid)
        assert r.status_code == 502 and "issuer mismatch" in r.text and "location" not in r.headers


async def test_refusals_count_towards_the_lockout(app, idp):
    a, provider, _ = app
    idp.claims = {"sub": "another-person"}
    async with client_for(a) as c:
        for _ in range(10):
            _, pid, _ = await start(c)
            url, cookie = await to_provider(c, pid)
            assert (await callback(c, *idp.login(url), cookie)).status_code == 403
        idp.claims = {"sub": OWNER}
        _, pid, _ = await start(c)
        assert (await press(c, pid)).status_code == 429


async def test_client_secret_is_sent_when_set(tmp_path, monkeypatch, idp):
    a, provider, s = make_app(tmp_path, monkeypatch, OIDC_CLIENT_SECRET="a-client-secret-value")
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        assert (await callback(c, *idp.login(url), cookie)).status_code == 302
        assert idp.token_requests[-1]["client_secret"] == "a-client-secret-value"


async def test_owner_by_email_ignores_case_and_needs_a_verified_address(tmp_path, monkeypatch, idp):
    a, provider, _ = make_app(tmp_path, monkeypatch, OIDC_OWNER_CLAIM="email", OIDC_OWNER="owner@example.org")
    async with client_for(a) as c:
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        assert (await callback(c, *idp.login(url), cookie)).status_code == 302
        idp.claims = {**idp.claims, "email_verified": False}
        _, pid, _ = await start(c)
        url, cookie = await to_provider(c, pid)
        assert (await callback(c, *idp.login(url), cookie)).status_code == 403


def test_password_page_is_unchanged_without_oidc(tmp_path, monkeypatch):
    for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_OWNER", "OIDC_NAME", "OIDC_CLIENT_SECRET", "OIDC_OWNER_CLAIM"):
        monkeypatch.delenv(k, raising=False)
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", MCP_PUBLIC_URL=BASE,
                     MCP_OWNER_PASSWORD=PASSWORD, DATA_DIR=str(tmp_path)).items():
        monkeypatch.setenv(k, v)
    s = Settings.from_env()
    s.validate_for_server()
    assert not s.oidc_enabled
    mcp, _ = create_server(s)
    paths = {getattr(r, "path", "") for r in mcp.streamable_http_app(host="0.0.0.0").routes}
    assert oidc.CALLBACK_PATH not in paths and "/login" in paths
    assert 'name="t"' not in auth._PASSWORD_FIELDS and 'type="password"' in auth._PASSWORD_FIELDS


@pytest.mark.parametrize("env, message", [
    (dict(OIDC_ISSUER="http://id.example.org/"), "OIDC_ISSUER"),
    (dict(OIDC_ISSUER=ISSUER, OIDC_CLIENT_ID=""), "OIDC_CLIENT_ID"),
    (dict(OIDC_ISSUER=ISSUER, OIDC_CLIENT_ID=CLIENT_ID, OIDC_OWNER=""), "OIDC_OWNER"),
    (dict(OIDC_ISSUER="", OIDC_CLIENT_ID=CLIENT_ID, OIDC_OWNER=""), "OIDC_ISSUER"),
    (dict(OIDC_ISSUER=ISSUER, OIDC_CLIENT_ID=CLIENT_ID, OIDC_OWNER=OWNER, OIDC_OWNER_CLAIM="two words"), "OIDC_OWNER_CLAIM"),
])
def test_half_set_sign_in_stops_the_server(tmp_path, monkeypatch, env, message):
    base = dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", MCP_PUBLIC_URL=BASE,
                MCP_OWNER_PASSWORD=PASSWORD, DATA_DIR=str(tmp_path), OIDC_ISSUER="", OIDC_CLIENT_ID="", OIDC_OWNER="",
                OIDC_CLIENT_SECRET="", OIDC_OWNER_CLAIM="sub")
    for k, v in {**base, **env}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        Settings.from_env().validate_for_server()
    assert message in str(e.value)
