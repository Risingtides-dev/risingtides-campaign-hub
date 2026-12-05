"""Operator session gate for the Sound Assignments proxy."""
from __future__ import annotations

import pytest
import requests as _requests

WRITE_KEY = "hub-write-key-for-session-tests-xyz"
OP_PASSWORD = "a-valid-operator-password-at-least-32-chars-long!!"
LAB_KEY = "content-lab-api-key-for-session-tests"
LAB_URL = "http://lab.invalid"


def _full_config(app):
    app.config.update(
        HUB_WRITE_KEY=WRITE_KEY,
        SOUND_ASSIGNMENTS_OPERATOR_PASSWORD=OP_PASSWORD,
        CONTENT_LAB_HUB_API_KEY=LAB_KEY,
        CONTENT_LAB_URL=LAB_URL,
    )


def _fake_lab(monkeypatch):
    def handler(method, url, **kwargs):
        r = _requests.Response()
        r.status_code = 200
        r.headers["Content-Type"] = "application/json"
        r._content = b'{"ok":true}'
        return r
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.requests.request", handler)


def _login(client, password=OP_PASSWORD):
    return client.post(
        "/api/sound-assignments/login",
        json={"password": password},
        headers={"Sec-Fetch-Site": "same-origin"},
    )


# ── Configuration gate ──────────────────────────────────────────────────────


@pytest.mark.parametrize("patch,value", [
    ("HUB_WRITE_KEY", ""),
    ("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "short"),
    ("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", WRITE_KEY),  # same as write key
    ("CONTENT_LAB_HUB_API_KEY", ""),
])
def test_incomplete_config_fails_closed(app, client, patch, value):
    _full_config(app)
    app.config[patch] = value
    resp = client.get("/api/sound-assignments/session")
    assert resp.status_code == 503


# ── Service key path ───────────────────────────────────────────────────────


def test_service_key_bypasses_operator_config(app, client, monkeypatch):
    # Only HUB_WRITE_KEY set; operator password absent — service callers still work.
    app.config.update(HUB_WRITE_KEY=WRITE_KEY, CONTENT_LAB_URL=LAB_URL)
    _fake_lab(monkeypatch)
    resp = client.get("/api/sound-assignments/posters", headers={"X-Hub-Write-Key": WRITE_KEY})
    assert resp.status_code == 200


# ── Unauthenticated ────────────────────────────────────────────────────────


def test_unauthenticated_returns_401(app, client):
    _full_config(app)
    assert client.get("/api/sound-assignments/posters").status_code == 401
    assert client.post("/api/sound-assignments/pages/p1/playlist/songs",
                       json={"sound_id": "s1"}).status_code == 401


# ── Cross-origin login refusal ─────────────────────────────────────────────


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example.com"},
    {},  # no Origin and no Sec-Fetch-Site: same-origin
])
def test_cross_origin_login_refused(app, client, headers):
    _full_config(app)
    resp = client.post("/api/sound-assignments/login", json={"password": OP_PASSWORD}, headers=headers)
    assert resp.status_code == 403


# ── Login + session ────────────────────────────────────────────────────────


def test_login_issues_csrf_token(app, client):
    _full_config(app)
    data = _login(client).get_json()
    assert data["authenticated"] is True
    assert isinstance(data["csrf_token"], str) and len(data["csrf_token"]) > 20


def test_wrong_password_returns_401(app, client):
    _full_config(app)
    resp = _login(client, password="wrong-password-that-is-definitely-wrong!!")
    assert resp.status_code == 401


def test_session_endpoint_reflects_auth_state(app, client):
    _full_config(app)
    anonymous = client.get("/api/sound-assignments/session").get_json()
    assert anonymous["authenticated"] is False
    assert "csrf_token" not in anonymous
    _login(client)
    assert client.get("/api/sound-assignments/session").get_json()["authenticated"] is True


def test_session_endpoint_restores_csrf_token(app, client, monkeypatch):
    """A reload or new tab keeps the cookie but loses the page's in-memory token."""
    _full_config(app)
    _fake_lab(monkeypatch)
    login_token = _login(client).get_json()["csrf_token"]

    # The page reloads: it has no token in memory and only re-reads /session.
    restored = client.get("/api/sound-assignments/session").get_json()
    assert restored["authenticated"] is True
    assert restored["csrf_token"] == login_token

    # With that token the resumed session can perform a protected mutation.
    resp = client.post("/api/sound-assignments/pages/p1/playlist/songs",
                       json={"sound_id": "s1"},
                       headers={"X-CSRF-Token": restored["csrf_token"], "Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 200


def test_session_token_not_cached_and_cleared_on_logout(app, client):
    _full_config(app)
    resp = client.get("/api/sound-assignments/session")
    assert resp.headers["Cache-Control"] == "no-store"
    login_token = _login(client).get_json()["csrf_token"]
    resp = client.get("/api/sound-assignments/session")
    assert resp.headers["Cache-Control"] == "no-store"

    client.post("/api/sound-assignments/logout",
                headers={"X-CSRF-Token": login_token, "Sec-Fetch-Site": "same-origin"})
    after = client.get("/api/sound-assignments/session").get_json()
    assert after["authenticated"] is False
    assert "csrf_token" not in after


# ── CSRF enforcement ────────────────────────────────────────────────────────


def test_authenticated_read_needs_no_csrf(app, client, monkeypatch):
    _full_config(app)
    _fake_lab(monkeypatch)
    _login(client)
    assert client.get("/api/sound-assignments/posters").status_code == 200


def test_cookie_without_csrf_cannot_mutate(app, client):
    _full_config(app)
    _login(client)
    # Session present, CSRF header absent
    resp = client.post("/api/sound-assignments/pages/p1/playlist/songs",
                       json={"sound_id": "s1"}, headers={"Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 403


def test_authenticated_write_with_csrf_succeeds(app, client, monkeypatch):
    _full_config(app)
    _fake_lab(monkeypatch)
    csrf = _login(client).get_json()["csrf_token"]
    resp = client.post("/api/sound-assignments/pages/p1/playlist/songs",
                       json={"sound_id": "s1"},
                       headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 200


def test_cross_origin_write_blocked_even_with_csrf(app, client):
    _full_config(app)
    csrf = _login(client).get_json()["csrf_token"]
    resp = client.post("/api/sound-assignments/pages/p1/playlist/songs",
                       json={"sound_id": "s1"},
                       headers={"X-CSRF-Token": csrf, "Origin": "https://other.example.com"})
    assert resp.status_code == 403


# ── Cookie flags ────────────────────────────────────────────────────────────


def test_session_cookie_flags(app, client):
    _full_config(app)
    resp = _login(client)
    set_cookie = resp.headers.get("Set-Cookie", "")
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie


# ── Logout ─────────────────────────────────────────────────────────────────


def test_logout_clears_session(app, client):
    _full_config(app)
    csrf = _login(client).get_json()["csrf_token"]
    client.post("/api/sound-assignments/logout",
                headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"})
    assert client.get("/api/sound-assignments/session").get_json()["authenticated"] is False
