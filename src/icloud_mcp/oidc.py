"""Owner sign-in through an OpenID Connect identity provider, instead of typing MCP_OWNER_PASSWORD on the consent page.

This server stays the OAuth authorization server for MCP clients (registration, codes and tokens are unchanged). Only the
step that proves "the person approving is the owner" moves: the consent page sends the browser to the identity provider
(authorization code flow with PKCE, state and nonce), and the request is approved when the ID token that comes back is
valid and names the owner (OIDC_OWNER, compared with the claim OIDC_OWNER_CLAIM).

Nothing here trusts the browser: the ID token is fetched by this server straight from the provider's token endpoint and
its signature, issuer, audience, expiry and nonce are checked. A flow can only be finished by the browser that started it
(a cookie set when it starts), so a link to a half-finished sign-in is useless to anyone else.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from .config import Settings

log = logging.getLogger(__name__)

CALLBACK_PATH = "/login/sso/callback"
COOKIE = "icloud_mcp_sso"
_FLOW_TTL = 600
_MAX_FLOWS = 500            # sign-ins in progress; anyone can start one, so the table must stay bounded
_METADATA_TTL = 3600
_TIMEOUT = 10.0
# Signatures made with the provider's private key only. "none" and the HS* family (a shared secret) are never accepted.
_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")

_transport: httpx.AsyncBaseTransport | None = None    # tests put a fake identity provider here


class OidcError(Exception):
    """Sign-in could not be completed. The message is safe to show on the consent page; detail goes to the log."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _same_issuer(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


class OidcSignIn:
    def __init__(self, settings: Settings):
        self.s = settings
        self.redirect_uri = settings.public_url + CALLBACK_PATH
        self._lock = threading.Lock()
        self._flows: dict[str, dict[str, Any]] = {}     # sha256(state) -> flow
        self._metadata: dict[str, Any] | None = None
        self._metadata_at = 0.0
        self._jwks: dict[str, Any] | None = None

    # -- the provider's published configuration --------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, transport=_transport)

    def _endpoint_ok(self, url: Any) -> bool:
        """Endpoints must be https, like the issuer (plain http only for an issuer on this machine)."""
        if not isinstance(url, str):
            return False
        parts = urlsplit(url)
        local = (urlsplit(self.s.oidc_issuer).hostname or "") in ("localhost", "127.0.0.1")
        return parts.scheme == "https" or (parts.scheme == "http" and local and parts.hostname in ("localhost", "127.0.0.1"))

    async def metadata(self) -> dict[str, Any]:
        if self._metadata and time.time() - self._metadata_at < _METADATA_TTL:
            return self._metadata
        url = self.s.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration"
        try:
            async with self._client() as c:
                r = await c.get(url)
            r.raise_for_status()
            meta = r.json()
        except Exception as e:  # noqa: BLE001
            log.error("oidc: could not read %s: %s", url, type(e).__name__)
            raise OidcError("The sign-in service could not be reached. Try again in a moment.") from e
        if not isinstance(meta, dict) or not _same_issuer(str(meta.get("issuer", "")), self.s.oidc_issuer):
            log.error("oidc: %s names another issuer than OIDC_ISSUER; refusing to use it", url)
            raise OidcError("The sign-in service is not set up correctly (issuer mismatch). See the server log.")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not self._endpoint_ok(meta.get(key)):
                log.error("oidc: %s has no usable %s", url, key)
                raise OidcError("The sign-in service is not set up correctly. See the server log.")
        self._metadata, self._metadata_at = meta, time.time()
        return meta

    async def _signing_key(self, kid: str | None, alg: str) -> Any:
        """The provider's public key for this token. Keys are cached; an unknown key id makes one fresh download."""
        for fresh in (False, True):
            if self._jwks is None or fresh:
                meta = await self.metadata()
                try:
                    async with self._client() as c:
                        r = await c.get(meta["jwks_uri"])
                    r.raise_for_status()
                    self._jwks = r.json()
                except Exception as e:  # noqa: BLE001
                    log.error("oidc: could not read the provider's keys: %s", type(e).__name__)
                    raise OidcError("The sign-in service could not be reached. Try again in a moment.") from e
            keys = [k for k in (self._jwks or {}).get("keys", []) if isinstance(k, dict) and k.get("use", "sig") == "sig"]
            match = [k for k in keys if k.get("kid") == kid] if kid else (keys if len(keys) == 1 else [])
            if match:
                try:
                    return jwt.PyJWK(match[0], algorithm=alg).key
                except Exception as e:  # noqa: BLE001
                    raise OidcError("The sign-in service returned a key this server cannot use.") from e
        raise OidcError("The sign-in could not be verified (unknown signing key).")

    # -- one sign-in -------------------------------------------------------------------------------
    def _prune(self) -> None:
        now = time.time()
        self._flows = {k: v for k, v in self._flows.items() if v["expires_at"] > now}
        if len(self._flows) >= _MAX_FLOWS:      # oldest first; a real owner finishes within seconds
            for k in sorted(self._flows, key=lambda k: self._flows[k]["expires_at"])[:len(self._flows) - _MAX_FLOWS + 1]:
                del self._flows[k]

    async def begin(self, pid: str) -> tuple[str, str]:
        """Start a sign-in for the pending authorization `pid`. Returns the provider URL to send the browser to and the
        cookie value that ties the sign-in to this browser."""
        meta = await self.metadata()
        state, nonce, verifier, browser = (secrets.token_urlsafe(32) for _ in range(4))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self._lock:
            self._prune()
            self._flows[_hash(state)] = {"pid": pid, "nonce": nonce, "verifier": verifier, "browser": _hash(browser),
                                         "expires_at": time.time() + _FLOW_TTL}
        query = urlencode({"response_type": "code", "client_id": self.s.oidc_client_id, "redirect_uri": self.redirect_uri,
                           "scope": "openid profile email", "state": state, "nonce": nonce,
                           "code_challenge": challenge, "code_challenge_method": "S256"})
        sep = "&" if "?" in meta["authorization_endpoint"] else "?"
        return meta["authorization_endpoint"] + sep + query, browser

    def pid_for(self, state: str, cookie: str) -> str | None:
        """The pending authorization a returning browser belongs to, without using the sign-in up (to show an error on the
        right consent page). None unless the state is known and the browser is the one that started it."""
        with self._lock:
            flow = self._flows.get(_hash(state))
        if not flow or flow["expires_at"] < time.time() or not hmac.compare_digest(flow["browser"], _hash(cookie)):
            return None
        return flow["pid"]

    async def finish(self, state: str, code: str, cookie: str) -> tuple[str, dict[str, Any]]:
        """Complete a sign-in: returns (pid, verified ID token claims). Each state works once."""
        with self._lock:
            flow = self._flows.pop(_hash(state), None)
        if not flow or flow["expires_at"] < time.time():
            raise OidcError("This sign-in has expired. Return to the app and try connecting again.")
        if not hmac.compare_digest(flow["browser"], _hash(cookie)):
            log.warning("oidc: a sign-in was finished from another browser than the one that started it; refused")
            raise OidcError("This sign-in was started in another browser. Return to the app and try connecting again.")
        meta = await self.metadata()
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                "client_id": self.s.oidc_client_id, "code_verifier": flow["verifier"]}
        auth = None
        if self.s.oidc_client_secret:
            # client_secret_basic is the default a provider supports when it lists nothing (OpenID Connect Discovery 1.0)
            methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
            if "client_secret_post" in methods:
                form["client_secret"] = self.s.oidc_client_secret
            else:
                auth = httpx.BasicAuth(self.s.oidc_client_id, self.s.oidc_client_secret)
        try:
            async with self._client() as c:
                r = await c.post(meta["token_endpoint"], data=form, auth=auth, headers={"Accept": "application/json"})
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        except Exception as e:  # noqa: BLE001
            log.error("oidc: token request failed: %s", type(e).__name__)
            raise OidcError("The sign-in service could not be reached. Try again in a moment.") from e
        token = body.get("id_token") if isinstance(body, dict) else None
        if r.status_code != 200 or not isinstance(token, str):
            log.error("oidc: the token endpoint answered %s (%s)", r.status_code,
                      str(body.get("error", "no id_token"))[:60] if isinstance(body, dict) else "unreadable")
            raise OidcError("The sign-in service refused the sign-in. See the server log.")
        return flow["pid"], await self._verify(token, flow["nonce"], meta)

    async def _verify(self, token: str, nonce: str, meta: dict[str, Any]) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise OidcError("The sign-in could not be verified.") from e
        alg = header.get("alg")
        if alg not in _ALGORITHMS:
            log.error("oidc: ID token signed with %r; only public-key signatures are accepted (give the provider a signing key)",
                      str(alg)[:12])
            raise OidcError("The sign-in could not be verified (unsupported signature). See the server log.")
        key = await self._signing_key(header.get("kid"), alg)
        try:
            claims = jwt.decode(token, key=key, algorithms=[alg], audience=self.s.oidc_client_id, issuer=meta["issuer"],
                                leeway=60, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWTError as e:
            log.warning("oidc: ID token refused: %s", type(e).__name__)
            raise OidcError("The sign-in could not be verified.") from e
        aud = claims.get("aud")
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.s.oidc_client_id:
            log.warning("oidc: ID token refused: issued for several audiences and not to this client")
            raise OidcError("The sign-in could not be verified.")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
            log.warning("oidc: ID token refused: nonce does not match this sign-in")
            raise OidcError("The sign-in could not be verified.")
        return claims

    # -- who is the owner ----------------------------------------------------------------------------
    def is_owner(self, claims: dict[str, Any]) -> bool:
        claim = self.s.oidc_owner_claim
        value = claims.get(claim)
        if not isinstance(value, str) or not value:
            log.warning("oidc: the ID token has no %r claim to compare with OIDC_OWNER", claim)
            return False
        if claim == "email":
            if claims.get("email_verified") is False:
                log.warning("oidc: sign-in refused: the provider says this email address is not verified "
                            "(use OIDC_OWNER_CLAIM=sub, or have the provider verify addresses)")
                return False
            return value.casefold() in {o.casefold() for o in self.s.oidc_owner}
        return value in self.s.oidc_owner
