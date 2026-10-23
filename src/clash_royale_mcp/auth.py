"""OAuth 2.1 for the HTTP transport, following the MCP authorization spec.

The server is its own authorization server (discovery metadata, dynamic client
registration, PKCE) and hands the actual login off to GitHub. Only GitHub users listed
in MCP_ALLOWED_GITHUB_USERS get in.

Everything is stateless so it survives restarts and scale-to-zero hosting: client
registrations, authorization codes and tokens are all JWTs signed with MCP_AUTH_SECRET.
Rotating that secret invalidates everything at once, and removing a user from the
allow-list cuts them off on their next request.
"""

import hashlib
import hmac
import html
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
LOGIN_TTL = 600

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
CALLBACK_PATH = "/auth/github/callback"


@dataclass(frozen=True)
class AuthConfig:
    base_url: str
    signing_key: str
    github_client_id: str
    github_client_secret: str
    allowed_users: frozenset[str]

    @property
    def resource(self) -> str:
        """Canonical URL of the protected MCP endpoint (the RFC 8707 resource)."""
        return f"{self.base_url}/mcp"

    @classmethod
    def from_env(cls) -> "AuthConfig | None":
        """OAuth is on when GITHUB_CLIENT_ID is set; then everything else is required."""
        if not os.environ.get("GITHUB_CLIENT_ID"):
            return None
        required = ("MCP_BASE_URL", "MCP_AUTH_SECRET", "GITHUB_CLIENT_SECRET", "MCP_ALLOWED_GITHUB_USERS")
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"OAuth is enabled (GITHUB_CLIENT_ID is set) but missing: {', '.join(missing)}")
        if len(os.environ["MCP_AUTH_SECRET"]) < 32:
            raise RuntimeError("MCP_AUTH_SECRET must be at least 32 characters")
        users = os.environ["MCP_ALLOWED_GITHUB_USERS"].split(",")
        return cls(
            base_url=os.environ["MCP_BASE_URL"].rstrip("/"),
            signing_key=os.environ["MCP_AUTH_SECRET"],
            github_client_id=os.environ["GITHUB_CLIENT_ID"],
            github_client_secret=os.environ["GITHUB_CLIENT_SECRET"],
            allowed_users=frozenset(u.strip().lower() for u in users if u.strip()),
        )

    def settings(self) -> AuthSettings:
        return AuthSettings(
            issuer_url=self.base_url,
            resource_server_url=self.resource,
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        )


def api_keys_from_env() -> dict[str, str]:
    """MCP_API_KEYS="laptop=KEY,ci=KEY" (names optional) -> {key: name}."""
    keys = {}
    for i, entry in enumerate(e.strip() for e in os.environ.get("MCP_API_KEYS", "").split(",")):
        if not entry:
            continue
        name, sep, key = entry.partition("=")
        if not sep:
            name, key = f"key-{i + 1}", entry
        if len(key) < 32:
            raise RuntimeError(f"MCP_API_KEYS entry '{name}' must be at least 32 characters")
        keys[key] = name
    return keys


def match_api_key(token: str, keys: dict[str, str]) -> str | None:
    """Name of the API key equal to token, compared in constant time."""
    found = None
    for key, name in keys.items():
        if hmac.compare_digest(token.encode(), key.encode()):
            found = name
    return found


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _page(message: str, status: int) -> HTMLResponse:
    body = f"<!doctype html><title>Clash Royale MCP</title><p>{html.escape(message)}</p>"
    return HTMLResponse(body, status_code=status)


class GitHubOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, config: AuthConfig, api_keys: dict[str, str] | None = None):
        self.config = config
        # Static keys accepted alongside OAuth tokens, for scripts and header-capable clients.
        self.api_keys = api_keys or {}
        # Best-effort single use for codes and refresh tokens. This is per instance, so it is
        # an extra layer on top of the short code lifetime, not the only protection.
        self._used: dict[str, float] = {}

    # -- signing helpers --------------------------------------------------------------

    def _sign(self, typ: str, claims: dict[str, Any], ttl: int | None = None) -> str:
        now = int(time.time())
        payload = {**claims, "typ": typ, "iss": self.config.base_url, "iat": now}
        if ttl is not None:
            payload["exp"] = now + ttl
        return jwt.encode(payload, self.config.signing_key, algorithm="HS256")

    def _verify(self, typ: str, token: str, audience: str | None = None) -> dict[str, Any] | None:
        try:
            claims = jwt.decode(
                token,
                self.config.signing_key,
                algorithms=["HS256"],
                issuer=self.config.base_url,
                audience=audience,
            )
        except jwt.PyJWTError:
            return None
        return claims if claims.get("typ") == typ else None

    def _client_secret(self, client_id: str) -> str:
        message = f"client-secret:{client_id}".encode()
        return hmac.new(self.config.signing_key.encode(), message, hashlib.sha256).hexdigest()

    def _consume(self, token: str, expires_at: float) -> bool:
        """Mark a single-use token as used; False if it already was."""
        now = time.time()
        self._used = {k: exp for k, exp in self._used.items() if exp > now}
        key = _digest(token)
        if key in self._used:
            return False
        self._used[key] = expires_at
        return True

    def _allowed(self, user: str | None) -> bool:
        return bool(user) and user.lower() in self.config.allowed_users

    # -- dynamic client registration --------------------------------------------------

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Make the registration self-contained: the client_id *is* the signed metadata and
        # the secret is derived from it, so nothing has to be stored. The SDK returns this
        # same object to the client, so these replaced credentials are what it receives.
        metadata = client_info.model_dump(mode="json", exclude_none=True, exclude={"client_id", "client_secret"})
        client_info.client_id = self._sign("client", {"meta": metadata})
        if client_info.client_secret is not None:
            client_info.client_secret = self._client_secret(client_info.client_id)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        claims = self._verify("client", client_id)
        if claims is None:
            return None
        meta = claims["meta"]
        public = meta.get("token_endpoint_auth_method") == "none"
        return OAuthClientInformationFull.model_validate(
            {**meta, "client_id": client_id, "client_secret": None if public else self._client_secret(client_id)}
        )

    # -- authorization: MCP client -> us -> GitHub -> us -> MCP client ----------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        state = self._sign(
            "login",
            {"cid": _digest(client.client_id or ""), "params": params.model_dump(mode="json")},
            LOGIN_TTL,
        )
        query = urlencode({
            "client_id": self.config.github_client_id,
            "redirect_uri": self.config.base_url + CALLBACK_PATH,
            "state": state,
            "allow_signup": "false",
        })
        return f"{GITHUB_AUTHORIZE_URL}?{query}"

    async def github_callback(self, request: Request) -> Response:
        """GitHub redirects here after login; we send the user back to the MCP client."""
        login = self._verify("login", request.query_params.get("state", ""))
        if login is None:
            return _page("This login link is invalid or has expired. Start again from your MCP client.", 400)
        params = AuthorizationParams.model_validate(login["params"])
        back = str(params.redirect_uri)

        github_code = request.query_params.get("code")
        if not github_code:
            return RedirectResponse(construct_redirect_uri(back, error="access_denied", state=params.state), 302)

        user = await self._github_user(github_code)
        if user is None:
            return _page("Could not complete the GitHub login. Please try again.", 502)
        if not self._allowed(user):
            return RedirectResponse(
                construct_redirect_uri(
                    back,
                    error="access_denied",
                    error_description=f"GitHub user '{user}' is not allowed on this server",
                    state=params.state,
                ),
                302,
            )

        code = self._sign(
            "code",
            {"cid": login["cid"], "sub": user, "params": login["params"], "jti": secrets.token_urlsafe(16)},
            CODE_TTL,
        )
        return RedirectResponse(construct_redirect_uri(back, code=code, state=params.state), 302)

    async def _github_user(self, code: str) -> str | None:
        async with httpx.AsyncClient(timeout=10) as http:
            resp = await http.post(
                GITHUB_TOKEN_URL,
                data={
                    "client_id": self.config.github_client_id,
                    "client_secret": self.config.github_client_secret,
                    "code": code,
                    "redirect_uri": self.config.base_url + CALLBACK_PATH,
                },
                headers={"Accept": "application/json"},
            )
            token = resp.json().get("access_token") if resp.status_code == 200 else None
            if not token:
                return None
            resp = await http.get(
                GITHUB_USER_URL,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            return resp.json().get("login") if resp.status_code == 200 else None

    # -- tokens -----------------------------------------------------------------------

    def _issue(self, client_id: str, subject: str, scopes: list[str]) -> OAuthToken:
        claims = {"cid": _digest(client_id), "sub": subject, "scope": " ".join(scopes)}
        access = self._sign("access", {**claims, "aud": self.config.resource}, ACCESS_TTL)
        refresh = self._sign("refresh", {**claims, "jti": secrets.token_urlsafe(16)}, REFRESH_TTL)
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            refresh_token=refresh,
            scope=" ".join(scopes) or None,
        )

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        claims = self._verify("code", authorization_code)
        if claims is None or claims["cid"] != _digest(client.client_id or ""):
            return None
        p = claims["params"]
        return AuthorizationCode(
            code=authorization_code,
            scopes=p.get("scopes") or [],
            expires_at=claims["exp"],
            client_id=client.client_id or "",
            code_challenge=p["code_challenge"],
            redirect_uri=p["redirect_uri"],
            redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"],
            resource=p.get("resource"),
            subject=claims["sub"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not self._consume(authorization_code.code, authorization_code.expires_at):
            raise TokenError(error="invalid_grant", error_description="authorization code already used")
        if not self._allowed(authorization_code.subject):
            raise TokenError(error="invalid_grant", error_description="user is no longer allowed")
        return self._issue(client.client_id or "", authorization_code.subject or "", authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        claims = self._verify("refresh", refresh_token)
        if claims is None or claims["cid"] != _digest(client.client_id or "") or not self._allowed(claims["sub"]):
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id or "",
            scopes=claims["scope"].split(),
            expires_at=claims["exp"],
            subject=claims["sub"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        if not self._consume(refresh_token.token, refresh_token.expires_at or time.time() + REFRESH_TTL):
            raise TokenError(error="invalid_grant", error_description="refresh token already used")
        return self._issue(client.client_id or "", refresh_token.subject or "", scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        if (name := match_api_key(token, self.api_keys)) is not None:
            return AccessToken(
                token=token,
                client_id=f"api-key:{name}",
                scopes=[],
                resource=self.config.resource,
                subject=f"api-key:{name}",
            )
        claims = self._verify("access", token, audience=self.config.resource)
        if claims is None or not self._allowed(claims["sub"]):
            return None
        return AccessToken(
            token=token,
            client_id=claims["cid"],
            scopes=claims["scope"].split(),
            expires_at=claims["exp"],
            resource=self.config.resource,
            subject=claims["sub"],
            claims={"iss": claims["iss"]},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        # Tokens are stateless, so individual revocation isn't possible. Users are cut off by
        # removing them from MCP_ALLOWED_GITHUB_USERS; everything is revoked by rotating
        # MCP_AUTH_SECRET. Revocation is not advertised in the metadata.
        return None
