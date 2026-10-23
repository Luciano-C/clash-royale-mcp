"""End-to-end OAuth flow against the real HTTP app; only the GitHub call is faked."""

import asyncio
import base64
import dataclasses
import hashlib
import os
import secrets
import subprocess
import sys
import textwrap
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from clash_royale_mcp import auth, server

BASE = "http://localhost:8000"
REDIRECT = "http://localhost:9999/callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}


@pytest.fixture
def client():
    with TestClient(server.build_http_app(), base_url=BASE) as c:
        yield c


@pytest.fixture
def github_user(monkeypatch):
    """Fake the GitHub code exchange; set .login to choose who 'logs in'."""
    state = type("GitHubUser", (), {"login": "allowed-user"})()

    async def fake(code):
        return state.login

    monkeypatch.setattr(server.auth_provider, "_github_user", fake)
    return state


def register(client):
    resp = client.post("/register", json={
        "redirect_uris": [REDIRECT],
        "client_name": "test client",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post",
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def authorize(client, reg):
    """Run /authorize -> GitHub -> callback; return the redirect back to the MCP client."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    resp = client.get("/authorize", params={
        "response_type": "code",
        "client_id": reg["client_id"],
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "client-state",
        "resource": f"{BASE}/mcp",
    }, follow_redirects=False)
    assert resp.status_code == 302, resp.text
    github = urlparse(resp.headers["location"])
    assert github.netloc == "github.com"
    gh_state = parse_qs(github.query)["state"][0]

    resp = client.get("/auth/github/callback", params={"code": "gh-code", "state": gh_state}, follow_redirects=False)
    assert resp.status_code == 302, resp.text
    back = urlparse(resp.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == REDIRECT
    return parse_qs(back.query), verifier


def exchange(client, reg, code, verifier):
    return client.post("/token", data={
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT,
        "client_id": reg["client_id"],
        "client_secret": reg["client_secret"],
        "code_verifier": verifier,
        "resource": f"{BASE}/mcp",
    })


def login(client):
    reg = register(client)
    query, verifier = authorize(client, reg)
    resp = exchange(client, reg, query["code"][0], verifier)
    assert resp.status_code == 200, resp.text
    return reg, resp.json()


def mcp_call(client, token, path="/mcp"):
    headers = {**MCP_HEADERS, **({"Authorization": f"Bearer {token}"} if token else {})}
    return client.post(path, json=INITIALIZE, headers=headers)


def test_discovery_metadata(client):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].rstrip("/") == BASE
    assert meta["registration_endpoint"].endswith("/register")
    assert "S256" in meta["code_challenge_methods_supported"]

    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == f"{BASE}/mcp"


def test_mcp_requires_token(client):
    resp = mcp_call(client, None)
    assert resp.status_code == 401
    assert "resource_metadata" in resp.headers["www-authenticate"]


def test_full_flow_grants_mcp_access(client, github_user):
    _, tokens = login(client)
    assert mcp_call(client, tokens["access_token"]).status_code == 200
    # The "/" alias is protected the same way.
    assert mcp_call(client, tokens["access_token"], path="/").status_code == 200
    assert mcp_call(client, None, path="/").status_code == 401


def test_registration_is_stateless(client, github_user):
    reg = register(client)
    # A fresh provider with the same signing key (e.g. after a restart) still knows the client.
    fresh = server.GitHubOAuthProvider(server.auth_config)
    restored = asyncio.run(fresh.get_client(reg["client_id"]))
    assert restored is not None
    assert restored.client_secret == reg["client_secret"]
    assert [str(u) for u in restored.redirect_uris] == [REDIRECT]


def test_authorization_code_is_single_use(client, github_user):
    reg = register(client)
    query, verifier = authorize(client, reg)
    assert exchange(client, reg, query["code"][0], verifier).status_code == 200
    replay = exchange(client, reg, query["code"][0], verifier)
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"


def test_wrong_pkce_verifier_is_rejected(client, github_user):
    reg = register(client)
    query, _ = authorize(client, reg)
    resp = exchange(client, reg, query["code"][0], "wrong-verifier-" + "x" * 40)
    assert resp.status_code == 400


def test_refresh_rotates_and_is_single_use(client, github_user):
    reg, tokens = login(client)

    def refresh(token):
        return client.post("/token", data={
            "grant_type": "refresh_token",
            "refresh_token": token,
            "client_id": reg["client_id"],
            "client_secret": reg["client_secret"],
        })

    resp = refresh(tokens["refresh_token"])
    assert resp.status_code == 200, resp.text
    new = resp.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert mcp_call(client, new["access_token"]).status_code == 200
    assert refresh(tokens["refresh_token"]).status_code == 400


def test_user_not_on_allow_list_is_denied(client, github_user):
    github_user.login = "someone-else"
    reg = register(client)
    query, _ = authorize(client, reg)
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["client-state"]
    assert "code" not in query


def test_removing_user_revokes_existing_tokens(client, github_user, monkeypatch):
    _, tokens = login(client)
    assert mcp_call(client, tokens["access_token"]).status_code == 200
    monkeypatch.setattr(
        server.auth_provider, "config", dataclasses.replace(server.auth_config, allowed_users=frozenset())
    )
    assert mcp_call(client, tokens["access_token"]).status_code == 401


def test_tampered_or_foreign_tokens_are_rejected(client, github_user):
    _, tokens = login(client)
    head, body, sig = tokens["access_token"].split(".")
    assert mcp_call(client, f"{head}.{body}.{sig[::-1]}").status_code == 401
    # A refresh token is signed by us too, but it is not an access token.
    assert mcp_call(client, tokens["refresh_token"]).status_code == 401


API_KEY = "test-api-key-0123456789abcdef0123456789"


def test_api_key_works_alongside_oauth(client):
    assert mcp_call(client, API_KEY).status_code == 200
    assert mcp_call(client, API_KEY[:-1] + "x").status_code == 401


def test_api_key_only_mode():
    """Without OAuth configured, MCP_API_KEYS alone protects the server."""
    script = textwrap.dedent("""
        from starlette.testclient import TestClient
        from clash_royale_mcp import server
        assert server.auth_config is None
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        h = {"Accept": "application/json, text/event-stream"}
        with TestClient(server.build_http_app(), base_url="http://localhost:8000") as c:
            print(c.post("/mcp", json=body, headers=h).status_code,
                  c.post("/mcp", json=body, headers={**h, "Authorization": "Bearer wrong"}).status_code,
                  c.post("/mcp", json=body, headers={**h, "Authorization": "Bearer %s"}).status_code)
    """ % API_KEY)
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_CLIENT_ID"}
    env["GITHUB_CLIENT_ID"] = ""
    out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["401", "401", "200"]


def test_short_api_keys_are_rejected(monkeypatch):
    monkeypatch.setenv("MCP_API_KEYS", "laptop=short")
    with pytest.raises(RuntimeError, match="laptop"):
        auth.api_keys_from_env()


def test_invalid_login_state_shows_error_page(client):
    resp = client.get("/auth/github/callback", params={"code": "x", "state": "garbage"})
    assert resp.status_code == 400
