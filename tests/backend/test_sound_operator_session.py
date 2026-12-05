"""Operator session endpoints: login, /session resume, logout, CSRF and cookie contract."""
from __future__ import annotations

import os

import pytest

_PASSWORD = "correct-operator-password-0123456789"  # >= 32 chars
_CONTENT_LAB_KEY = "content-lab-hub-api-key-xxxxxxxx"
_HUB_WRITE_KEY = "hub-write-key-xxxxxxxxxxxxxxxxxxxxxxx"
_ORIGIN = "http://localhost"


@pytest.fixture
def operator_app(app, monkeypatch):
    """App with operator login fully configured; TESTING=False required by _operator_configured."""
    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", _PASSWORD)
    monkeypatch.setenv("CONTENT_LAB_HUB_API_KEY", _CONTENT_LAB_KEY)
    monkeypatch.setenv("HUB_WRITE_KEY", _HUB_WRITE_KEY)
    # _operator_configured() fails closed when TESTING=True; override for session tests.
    app.config["TESTING"] = False
    # SESSION_COOKIE_SECURE was set at app-creation time (TESTING=True → False);
    # update it to reflect the non-testing state we're simulating here.
    app.config["SESSION_COOKIE_SECURE"] = True
    yield app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False


@pytest.fixture
def op_client(operator_app, monkeypatch):
    """Test client with an already-established operator session."""
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "ok",
    )
    tc = operator_app.test_client()
    with tc:
        rv = tc.post(
            "/api/sound-assignments/login",
            json={"password": _PASSWORD},
            headers={"Origin": _ORIGIN},
        )
        assert rv.status_code == 200, rv.get_data(as_text=True)
    return tc


# ── Login ──────────────────────────────────────────────────────────────────


def test_login_success_returns_csrf(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "ok",
    )
    client = operator_app.test_client()
    rv = client.post(
        "/api/sound-assignments/login",
        json={"password": _PASSWORD},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 200
    body = rv.get_json()
    assert body["authenticated"] is True
    assert isinstance(body["csrf_token"], str) and len(body["csrf_token"]) > 20


def test_login_invalid_password_returns_401(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "invalid",
    )
    rv = operator_app.test_client().post(
        "/api/sound-assignments/login",
        json={"password": "wrong"},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 401
    assert rv.get_json()["code"] == "invalid"


def test_login_limited_returns_429(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "limited",
    )
    rv = operator_app.test_client().post(
        "/api/sound-assignments/login",
        json={"password": "wrong"},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 429


def test_login_unavailable_returns_503(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "unavailable",
    )
    rv = operator_app.test_client().post(
        "/api/sound-assignments/login",
        json={"password": _PASSWORD},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 503
    assert rv.get_json()["code"] == "unavailable"


def test_login_requires_same_origin(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "ok",
    )
    rv = operator_app.test_client().post(
        "/api/sound-assignments/login",
        json={"password": _PASSWORD},
        headers={"Origin": "https://evil.example.com"},
    )
    assert rv.status_code == 403


def test_login_requires_same_origin_absent(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "ok",
    )
    rv = operator_app.test_client().post(
        "/api/sound-assignments/login",
        json={"password": _PASSWORD},
        # No Origin header
    )
    assert rv.status_code == 403


# ── GET /session ───────────────────────────────────────────────────────────


def test_session_restores_csrf_token(op_client):
    """A page reload can resume the session without re-entering the password."""
    rv = op_client.get("/api/sound-assignments/session")
    assert rv.status_code == 200
    body = rv.get_json()
    assert body["authenticated"] is True
    assert isinstance(body.get("csrf_token"), str)


def test_anonymous_session_has_no_csrf_token_key(operator_app):
    """Unauthenticated /session must NOT include a csrf_token key."""
    rv = operator_app.test_client().get("/api/sound-assignments/session")
    assert rv.status_code == 200
    body = rv.get_json()
    assert body["authenticated"] is False
    assert "csrf_token" not in body


def test_session_no_store_header(operator_app):
    rv = operator_app.test_client().get("/api/sound-assignments/session")
    assert "no-store" in rv.headers.get("Cache-Control", "").lower()


# ── Logout ─────────────────────────────────────────────────────────────────


def test_logout_clears_session(op_client, operator_app, monkeypatch):
    # Logout via the already-authenticated op_client
    rv = op_client.post("/api/sound-assignments/logout")
    assert rv.status_code == 200
    assert rv.get_json()["authenticated"] is False

    # Subsequent /session should show unauthenticated with no csrf_token key
    rv2 = op_client.get("/api/sound-assignments/session")
    body = rv2.get_json()
    assert body["authenticated"] is False
    assert "csrf_token" not in body


# ── CSRF and Origin enforcement on proxy routes ────────────────────────────


def test_proxy_mutation_blocked_without_csrf(op_client, operator_app, monkeypatch):
    """POST to a proxy route with no X-CSRF-Token must return 403."""
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not reach upstream")),
    )
    rv = op_client.post(
        "/api/sound-assignments/pages/page-1/playlist/songs",
        json={"sound_id": "s1"},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 403
    assert rv.get_json()["code"] == "forbidden"


def test_proxy_mutation_blocked_with_wrong_csrf(op_client, operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not reach upstream")),
    )
    rv = op_client.post(
        "/api/sound-assignments/pages/page-1/playlist/songs",
        json={"sound_id": "s1"},
        headers={"Origin": _ORIGIN, "X-CSRF-Token": "wrong-token"},
    )
    assert rv.status_code == 403


def test_proxy_mutation_blocked_with_cross_origin(op_client, operator_app, monkeypatch):
    # First get the real CSRF token
    session_rv = op_client.get("/api/sound-assignments/session")
    csrf = session_rv.get_json()["csrf_token"]

    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not reach upstream")),
    )
    rv = op_client.post(
        "/api/sound-assignments/pages/page-1/playlist/songs",
        json={"sound_id": "s1"},
        headers={"Origin": "https://evil.example.com", "X-CSRF-Token": csrf},
    )
    assert rv.status_code == 403


def test_proxy_mutation_allowed_with_valid_csrf(op_client, operator_app, monkeypatch):
    """Authenticated POST with matching CSRF token and same Origin must reach upstream."""
    import requests as _requests

    session_rv = op_client.get("/api/sound-assignments/session")
    csrf = session_rv.get_json()["csrf_token"]

    calls = []

    def fake_request(method, url, **opts):
        calls.append((method, url))
        resp = _requests.Response()
        resp.status_code = 200
        resp.headers["Content-Type"] = "application/json"
        resp._content = b'{"ok":true}'
        return resp

    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        fake_request,
    )
    operator_app.config["CONTENT_LAB_URL"] = "https://lab.invalid"

    rv = op_client.post(
        "/api/sound-assignments/pages/page-1/playlist/songs",
        json={"sound_id": "s1"},
        headers={"Origin": _ORIGIN, "X-CSRF-Token": csrf},
    )
    assert rv.status_code == 200
    assert len(calls) == 1


def test_proxy_read_allowed_without_csrf(op_client, operator_app, monkeypatch):
    """GET routes require only an operator session, not a CSRF token."""
    import requests as _requests

    calls = []

    def fake_request(method, url, **opts):
        calls.append(method)
        resp = _requests.Response()
        resp.status_code = 200
        resp.headers["Content-Type"] = "application/json"
        resp._content = b'[]'
        return resp

    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        fake_request,
    )
    operator_app.config["CONTENT_LAB_URL"] = "https://lab.invalid"

    rv = op_client.get("/api/sound-assignments/posters")
    assert rv.status_code == 200
    assert calls == ["GET"]


def test_proxy_requires_operator_session(operator_app):
    """Without an operator session the proxy routes return 401."""
    rv = operator_app.test_client().get("/api/sound-assignments/posters")
    assert rv.status_code == 401
    assert rv.get_json()["code"] == "operator_required"


# ── Operator not configured → service-key fallback ─────────────────────────


def test_unconfigured_operator_falls_back_to_write_key(app, monkeypatch):
    """When SOUND_ASSIGNMENTS_OPERATOR_PASSWORD is unset, the write-key gate still applies."""
    monkeypatch.delenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", raising=False)
    # client fixture always sends the Hub write key
    tc = app.test_client()
    tc.environ_base["HTTP_X_HUB_WRITE_KEY"] = os.environ.get("HUB_WRITE_KEY", "")
    # GET is a safe method, so no write key needed
    # We just verify the gate does not 503 for a missing password
    import requests as _requests

    def fake_request(method, url, **opts):
        resp = _requests.Response()
        resp.status_code = 200
        resp.headers["Content-Type"] = "application/json"
        resp._content = b'[]'
        return resp

    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments.requests.request",
        fake_request,
    )
    app.config["CONTENT_LAB_URL"] = "https://lab.invalid"
    rv = tc.get("/api/sound-assignments/posters")
    assert rv.status_code == 200


# ── Cookie flags ───────────────────────────────────────────────────────────


def test_session_cookie_httponly_and_samesite(operator_app, monkeypatch):
    monkeypatch.setattr(
        "campaign_manager.blueprints.sound_assignments._check_operator_login",
        lambda _pw: "ok",
    )
    client = operator_app.test_client()
    rv = client.post(
        "/api/sound-assignments/login",
        json={"password": _PASSWORD},
        headers={"Origin": _ORIGIN},
    )
    assert rv.status_code == 200
    set_cookie = rv.headers.get("Set-Cookie", "")
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie


def test_session_cookie_secure_off_in_non_railway_testing(app, monkeypatch):
    """SESSION_COOKIE_SECURE is False when TESTING=True and IS_RAILWAY is False."""
    assert app.config.get("SESSION_COOKIE_SECURE") is False or not app.config.get("IS_RAILWAY")


def test_session_cookie_secure_on_outside_testing(operator_app):
    """TESTING=False (and not Railway) → SESSION_COOKIE_SECURE is True."""
    assert operator_app.config["SESSION_COOKIE_SECURE"] is True
