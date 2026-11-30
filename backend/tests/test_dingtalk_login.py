from __future__ import annotations

import json
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import connect, now_iso
from backend.app.main import app


@pytest.fixture
def web_client(monkeypatch):
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "hybrid")
    monkeypatch.setenv("PAYMENT_PUBLIC_BASE_URL", "https://payment.example.test")
    monkeypatch.setenv("DINGTALK_APPKEY", "cashier-app")
    monkeypatch.setenv("DINGTALK_APPSECRET", "test-private-key")
    monkeypatch.delenv("EIMS_ISSUER", raising=False)
    with TestClient(app, base_url="https://payment.example.test") as client:
        yield client


def start(client):
    response = client.get("/api/auth/dingtalk/start", follow_redirects=False)
    assert response.status_code == 302
    url = urlsplit(response.headers["location"])
    assert (url.scheme, url.netloc, url.path) == ("https", "login.dingtalk.com", "/oauth2/auth")
    params = parse_qs(url.query)
    assert params["client_id"] == ["cashier-app"]
    assert params["redirect_uri"] == ["https://payment.example.test/api/auth/dingtalk/callback"]
    assert params["scope"] == ["openid"] and params["prompt"] == ["consent"]
    assert params["response_type"] == ["code"]
    assert "HttpOnly" in response.headers["set-cookie"] and "Secure" in response.headers["set-cookie"]
    return params["state"][0]


def callback(client, state, **params):
    return client.get("/api/auth/dingtalk/callback", params={"state": state, **params}, follow_redirects=False)


@pytest.fixture
def directory(web_client, monkeypatch):
    from backend.app import dingtalk_sso

    enterprise_user_id = uuid.uuid4().hex
    result = {"errcode": "0", "result": {"contact_type": "0", "userid": enterprise_user_id}}
    endpoints = []

    def reply(request):
        path = request.url.path
        endpoints.append(path)
        if path == "/v1.0/oauth2/userAccessToken":
            assert json.loads(request.content) == {
                "clientId": "cashier-app", "clientSecret": "test-private-key",
                "grantType": "authorization_code", "code": "one-use-code",
            }
            payload = {"accessToken": "personal-token"}
        elif path == "/v1.0/contact/users/me":
            assert request.headers["x-acs-dingtalk-access-token"] == "personal-token"
            payload = {"unionId": "union-id", "nick": "admin", "email": "admin"}
        elif path == "/v1.0/oauth2/accessToken":
            assert json.loads(request.content) == {"appKey": "cashier-app", "appSecret": "test-private-key"}
            payload = {"accessToken": "corporate-token"}
        else:
            assert (request.url.host, path) == ("oapi.dingtalk.com", "/topapi/user/getbyunionid")
            assert request.url.params["access_token"] == "corporate-token"
            assert json.loads(request.content) == {"unionid": "union-id"}
            payload = result
        return httpx.Response(200, json=payload)

    client_class = httpx.Client
    monkeypatch.setattr(dingtalk_sso.httpx, "Client", lambda **kwargs: client_class(transport=httpx.MockTransport(reply), **kwargs))
    with connect() as conn:
        user_id = conn.execute(
            """INSERT INTO users (username, password_hash, role, display_name, dingtalk_user_id, created_at)
               VALUES (?, 'unused', 'business', 'admin', ?, ?)""",
            (f"bound-{enterprise_user_id}", enterprise_user_id, now_iso()),
        ).lastrowid
        conn.execute("INSERT INTO user_sheet_permissions (user_id, sheet_name, created_at) VALUES (?, 'Example Sheet', ?)",
                     (user_id, now_iso()))
    return result, endpoints, user_id


def test_hybrid_uses_dingtalk_without_eims_credentials(web_client):
    assert web_client.get("/api/auth/config").json() == {"mode": "hybrid"}
    assert web_client.get("/api/auth/eims/start", follow_redirects=False).status_code == 404
    assert start(web_client)


def test_dingtalk_uses_bound_local_account_and_retires_previous_session(web_client, directory, monkeypatch):
    _, endpoints, user_id = directory
    assert web_client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 200
    old_token = web_client.cookies.get("session")
    state = start(web_client)
    assert web_client.get("/api/me").status_code == 401
    response = callback(web_client, state, authCode="one-use-code", code="one-use-code")
    assert response.headers["location"] == "/"
    assert response.headers["Cache-Control"] == "no-store"
    user = web_client.get("/api/me").json()["user"]
    assert (user["id"], user["role"], user["sheet_permissions"]) == (user_id, "business", ["Example Sheet"])
    with connect() as conn:
        assert not conn.execute("SELECT 1 FROM sessions WHERE token = ?", (old_token,)).fetchone()
        assert conn.execute("SELECT auth_source FROM sessions WHERE token = ?", (web_client.cookies.get("session"),)).fetchone()[0] == "dingtalk"
    assert callback(web_client, state, authCode="one-use-code").headers["location"] == "/?sso_error=invalid_state"
    assert len(endpoints) == 4
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "local")
    assert web_client.get("/api/me").status_code == 401
    assert web_client.get("/api/auth/dingtalk/start").status_code == 404
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "hybrid")
    assert web_client.post("/api/auth/logout").json() == {"status": "ok"}
    assert web_client.get("/api/me").status_code == 401


@pytest.mark.parametrize(("field", "value", "error"), [
    ("contact_type", 1, "dingtalk_not_member"),
    ("contact_type", None, "dingtalk_directory_failed"),
    ("userid", "unbound", "dingtalk_binding_missing"),
    ("errcode", 60121, "dingtalk_not_member"),
    ("errcode", 50002, "dingtalk_directory_failed"),
    ("account", "disabled", "account_disabled"),
    ("account", "deleted", "dingtalk_binding_missing"),
])
def test_dingtalk_denies_unusable_identities(web_client, directory, field, value, error):
    result, _, user_id = directory
    if field == "account":
        with connect() as conn:
            if value == "disabled":
                conn.execute("UPDATE users SET active = 0 WHERE id = ?", (user_id,))
            else:
                conn.execute("UPDATE users SET deleted_at = ? WHERE id = ?", (now_iso(), user_id))
    elif field == "errcode":
        result[field] = value
    else:
        result["result"][field] = value
    response = callback(web_client, start(web_client), code="one-use-code")
    assert response.headers["location"] == f"/?sso_error={error}"
    assert web_client.get("/api/me").status_code == 401


def test_dingtalk_validates_state_and_consumes_cancelled_flow(web_client, directory):
    _, endpoints, _ = directory
    state = start(web_client)
    assert callback(web_client, state + "x", code="one-use-code").headers["location"] == "/?sso_error=invalid_state"
    state = start(web_client)
    assert callback(web_client, state, error="access_denied").headers["location"] == "/?sso_error=access_denied"
    with connect() as conn:
        assert not conn.execute("SELECT 1 FROM sso_transactions WHERE state = ?", (state,)).fetchone()
    assert callback(web_client, state, code="one-use-code").headers["location"] == "/?sso_error=invalid_state"
    assert endpoints == []


@pytest.mark.parametrize("change", ["provider", "expiry", "cookie"])
def test_callback_requires_current_browser_flow_for_dingtalk(web_client, directory, change):
    state = start(web_client)
    with connect() as conn:
        if change == "provider":
            conn.execute("UPDATE sso_transactions SET provider = 'eims' WHERE state = ?", (state,))
        elif change == "expiry":
            conn.execute("UPDATE sso_transactions SET expires_at = 0 WHERE state = ?", (state,))
        else:
            web_client.cookies.clear()
    assert callback(web_client, state, code="one-use-code").headers["location"] == "/?sso_error=invalid_state"
    assert directory[1] == []


def test_token_exchange_error_returns_to_login_and_consumes_flow(web_client, monkeypatch):
    from backend.app import dingtalk_sso

    def timeout(request):
        raise httpx.ReadTimeout("DingTalk unavailable", request=request)

    client_class = httpx.Client
    monkeypatch.setattr(dingtalk_sso.httpx, "Client", lambda **kwargs: client_class(transport=httpx.MockTransport(timeout), **kwargs))
    state = start(web_client)
    response = callback(web_client, state, authCode="one-use-code")
    assert response.headers["location"] == "/?sso_error=dingtalk_token_failed"
    assert web_client.get("/api/me").status_code == 401
    with connect() as conn:
        assert not conn.execute("SELECT 1 FROM sso_transactions WHERE state = ?", (state,)).fetchone()


def test_missing_dingtalk_credentials_keeps_password_login_available(web_client, monkeypatch):
    monkeypatch.setenv("DINGTALK_APPSECRET", "")
    response = web_client.get("/api/auth/dingtalk/start", follow_redirects=False)
    assert response.headers["location"] == "/?sso_error=dingtalk_not_configured"
    assert web_client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 200
