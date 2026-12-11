"""Sound Assignments operator login, session resume, logout, origin and CSRF."""
from __future__ import annotations

import pytest
import requests

from campaign_manager import create_app

PASSWORD = "operator-password-0123456789-abcdef"
ORIGIN = "http://localhost"
LAB = "campaign_manager.blueprints.sound_assignments.requests.request"


@pytest.fixture(autouse=True)
def configured(app, monkeypatch):
    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", PASSWORD)
    app.config.update(CONTENT_LAB_URL="https://lab.invalid", CONTENT_LAB_HUB_API_KEY="lab-key")


@pytest.fixture
def lab(monkeypatch):
    calls = []

    def fake(method, url, **options):
        calls.append((method, url))
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = b"{}"
        return response

    monkeypatch.setattr(LAB, fake)
    return calls


def _login(client, password=PASSWORD, origin=ORIGIN):
    headers = {"Origin": origin} if origin else {}
    return client.post("/api/sound-assignments/login", json={"password": password}, headers=headers)


def test_login_returns_token_and_session_restores_it(anon_client):
    response = _login(anon_client)
    assert response.status_code == 200
    token = response.json["csrf_token"]
    assert response.json["authenticated"] is True and len(token) >= 32
    assert response.headers["Cache-Control"] == "no-store"
    resumed = anon_client.get("/api/sound-assignments/session")
    assert resumed.json == {"authenticated": True, "csrf_token": token}
    assert resumed.headers["Cache-Control"] == "no-store"


def test_anonymous_session_has_no_token_key(anon_client):
    response = anon_client.get("/api/sound-assignments/session")
    assert response.status_code == 200
    assert response.json == {"authenticated": False}
    assert "csrf_token" not in response.json
    assert response.headers["Cache-Control"] == "no-store"


def test_logout_clears_token(anon_client):
    token = _login(anon_client).json["csrf_token"]
    out = anon_client.post("/api/sound-assignments/logout",
                           headers={"Origin": ORIGIN, "X-CSRF-Token": token})
    assert out.status_code == 200 and out.headers["Cache-Control"] == "no-store"
    assert anon_client.get("/api/sound-assignments/session").json == {"authenticated": False}
    assert anon_client.get("/api/sound-assignments/status").status_code == 401


def test_logout_requires_same_origin(anon_client):
    token = _login(anon_client).json["csrf_token"]
    assert anon_client.post("/api/sound-assignments/logout", headers={
        "Origin": "https://evil.test", "X-CSRF-Token": token,
    }).status_code == 403
    assert anon_client.get("/api/sound-assignments/session").json["authenticated"] is True


@pytest.mark.parametrize("token", [None, "wrong", "non-ascii-\u00e9"])
def test_logout_requires_csrf_and_preserves_session_on_refusal(anon_client, lab, token):
    session_token = _login(anon_client).json["csrf_token"]
    headers = {"Origin": ORIGIN}
    if token is not None:
        headers["X-CSRF-Token"] = token
    response = anon_client.post("/api/sound-assignments/logout", headers=headers)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    assert anon_client.get("/api/sound-assignments/session").json == {
        "authenticated": True, "csrf_token": session_token,
    }
    assert lab == []


def test_service_key_cannot_bypass_logout_csrf(client, lab):
    token = _login(client).json["csrf_token"]
    response = client.post("/api/sound-assignments/logout", headers={"Origin": ORIGIN})
    assert response.status_code == 403
    assert client.get("/api/sound-assignments/session").json["csrf_token"] == token
    assert lab == []


def test_logout_requires_live_session(anon_client, lab):
    response = anon_client.post("/api/sound-assignments/logout", headers={
        "Origin": ORIGIN, "X-CSRF-Token": "forged",
    })
    assert response.status_code == 403
    assert anon_client.get("/api/sound-assignments/session").json == {"authenticated": False}
    assert lab == []


@pytest.mark.parametrize("origin", [None, "https://evil.test"])
def test_login_requires_same_origin(anon_client, origin):
    assert _login(anon_client, origin=origin).status_code == 403
    assert anon_client.get("/api/sound-assignments/session").json == {"authenticated": False}


def test_wrong_password_is_401_and_creates_no_session(anon_client):
    response = _login(anon_client, password="wrong")
    assert response.status_code == 401
    assert "csrf_token" not in response.json
    assert anon_client.get("/api/sound-assignments/session").json == {"authenticated": False}


def test_non_ascii_password_is_invalid_not_unavailable(anon_client):
    assert _login(anon_client, password="p\u00e4ssword").status_code == 401


def test_repeated_failures_are_limited(anon_client):
    codes = [_login(anon_client, password="wrong").status_code for _ in range(10)]
    assert codes == [401] * 9 + [429]
    assert _login(anon_client).status_code == 429


def test_login_unavailable_without_storage(anon_client, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments._check_operator_login", lambda _p: "unavailable")
    assert _login(anon_client).status_code == 503


def test_routes_need_a_session(anon_client, lab):
    response = anon_client.get("/api/sound-assignments/status")
    assert (response.status_code, response.json["error"]) == (401, "Operator login required.")
    assert lab == []


def test_session_allows_reads_and_enforces_origin_and_csrf_on_writes(anon_client, lab, monkeypatch):
    # Browser writes reach this gate through staff delegation; isolate it from the Hub key gate.
    monkeypatch.setattr("campaign_manager.utils.hub_auth.write_gate_exempt", lambda _endpoint: True)
    token = _login(anon_client).json["csrf_token"]
    assert anon_client.get("/api/sound-assignments/status").status_code == 200
    path = "/api/sound-assignments/sync"
    assert anon_client.post(path, headers={"Origin": ORIGIN}).status_code == 403
    assert anon_client.post(path, headers={"Origin": ORIGIN, "X-CSRF-Token": "nope"}).status_code == 403
    assert anon_client.post(path, headers={"X-CSRF-Token": token}).status_code == 403
    assert anon_client.post(path, headers={"Origin": "https://evil.test", "X-CSRF-Token": token}).status_code == 403
    assert lab == [("GET", "https://lab.invalid/api/telegram/status")]
    ok = anon_client.post(path, headers={"Origin": ORIGIN, "X-CSRF-Token": token})
    assert ok.status_code == 200
    assert lab[-1] == ("POST", "https://lab.invalid/api/telegram/sounds/sync")


@pytest.mark.parametrize("method,path", [("GET", "status"), ("POST", "sync")])
def test_server_key_skips_operator_session_but_not_for_auth_routes(app, client, lab, monkeypatch, method, path):
    monkeypatch.delenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD")
    app.config["CONTENT_LAB_HUB_API_KEY"] = ""
    app.secret_key = ""
    assert client.open("/api/sound-assignments/" + path, method=method).status_code == 200
    # The service key does not log anyone in or expose a token.
    assert client.get("/api/sound-assignments/session").status_code == 503


@pytest.mark.parametrize("key", [None, "  ", "short"])
def test_missing_hub_configuration_blocks_live_sessions(anon_client, lab, monkeypatch, key):
    _login(anon_client)
    if key is None:
        monkeypatch.delenv("HUB_WRITE_KEY")
    else:
        monkeypatch.setenv("HUB_WRITE_KEY", key)
    for method, path in [("GET", "status"), ("GET", "session"), ("POST", "login"), ("POST", "logout")]:
        response = anon_client.open("/api/sound-assignments/" + path, method=method,
                                    headers={"Origin": ORIGIN})
        assert response.status_code == 503
        assert response.headers["Cache-Control"] == "no-store"
    assert lab == []


def test_same_origin_fetch_metadata_allows_login_and_csrf_write(anon_client, lab):
    headers = {"Sec-Fetch-Site": "same-origin"}
    response = anon_client.post("/api/sound-assignments/login", json={"password": PASSWORD}, headers=headers)
    assert response.status_code == 200
    assert anon_client.post(SYNC, headers=headers).status_code == 403
    headers["X-CSRF-Token"] = response.json["csrf_token"]
    assert anon_client.post(SYNC, headers=headers).status_code == 200
    assert lab == [("POST", "https://lab.invalid/api/telegram/sounds/sync")]


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.test", "Sec-Fetch-Site": "same-origin"},
    {"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
def test_conflicting_origin_or_fetch_metadata_cannot_login(anon_client, headers):
    assert anon_client.post("/api/sound-assignments/login", json={"password": PASSWORD},
                            headers=headers).status_code == 403


def test_railway_requires_https_origin_even_in_testing(app, anon_client):
    app.config["IS_RAILWAY"] = True
    assert _login(anon_client).status_code == 403
    assert _login(anon_client, origin="https://localhost").status_code == 200


def test_cookie_without_csrf_is_not_a_live_session(anon_client, lab):
    with anon_client.session_transaction() as state:
        state["sound_operator"] = True
    assert anon_client.get("/api/sound-assignments/session").json == {"authenticated": False}
    assert anon_client.post(SYNC, headers={"Origin": ORIGIN, "X-CSRF-Token": "forged"}).status_code == 401
    assert lab == []


@pytest.mark.parametrize("setup", [
    lambda m, a: m.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "short"),
    lambda m, a: m.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "test-hub-write-key-xxxxxxxxxxxxxxxx"),
    lambda m, a: m.delenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD"),
    lambda m, a: a.config.update(CONTENT_LAB_HUB_API_KEY=""),
])
def test_unconfigured_operator_access_is_503(app, anon_client, monkeypatch, setup):
    setup(monkeypatch, app)
    for method, path in [("GET", "session"), ("GET", "status"), ("POST", "login")]:
        response = anon_client.open("/api/sound-assignments/" + path, method=method,
                                    json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        assert (response.status_code, response.json["code"]) == (503, "sound_operator_unconfigured")


def test_missing_secret_key_outside_testing_is_503(app, anon_client):
    app.config["TESTING"] = False
    app.secret_key = ""
    assert anon_client.get("/api/sound-assignments/session").status_code == 503


def test_cookie_flags_and_lifetime(db, monkeypatch):
    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", PASSWORD)
    prod = create_app({"DATABASE_URL": "", "CORS_ORIGINS": ["http://localhost"], "SCHEDULER_ENABLED": False})
    assert prod.config["SESSION_COOKIE_HTTPONLY"] is True
    assert prod.config["SESSION_COOKIE_SAMESITE"] == "Strict"
    assert prod.config["SESSION_COOKIE_SECURE"] is True
    assert prod.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 30 * 60
    railway = create_app({"DATABASE_URL": "", "CORS_ORIGINS": ["http://localhost"], "SCHEDULER_ENABLED": False,
                          "TESTING": True, "IS_RAILWAY": True})
    assert railway.config["SESSION_COOKIE_SECURE"] is True


def test_session_cookie_is_httponly_strict_and_expires_in_30_minutes(app, anon_client):
    cookie = next(v for k, v in _login(anon_client).headers if k == "Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert "Max-Age=1800" in cookie or "Expires=" in cookie


SYNC = "/api/sound-assignments/sync"


def test_operator_session_lends_write_key_but_still_needs_csrf(anon_client, lab):
    # No staff session and no key header: only the operator session can reach the lab.
    token = _login(anon_client).json["csrf_token"]
    assert anon_client.post(SYNC, headers={"Origin": ORIGIN}).status_code == 403
    assert anon_client.post(SYNC, headers={"Origin": ORIGIN, "X-CSRF-Token": "nope"}).status_code == 403
    assert anon_client.post(SYNC, headers={"Origin": "https://evil.test", "X-CSRF-Token": token}).status_code == 403
    assert anon_client.post(SYNC, headers={"X-CSRF-Token": token}).status_code == 403
    assert lab == []


def test_valid_csrf_with_operator_session_reaches_lab(anon_client, lab):
    token = _login(anon_client).json["csrf_token"]
    response = anon_client.post(SYNC, headers={"Origin": ORIGIN, "X-CSRF-Token": token})
    assert response.status_code == 200
    assert lab == [("POST", "https://lab.invalid/api/telegram/sounds/sync")]


def test_read_with_operator_session_needs_no_csrf(anon_client, lab):
    _login(anon_client)
    assert anon_client.get("/api/sound-assignments/status").status_code == 200
    assert lab == [("GET", "https://lab.invalid/api/telegram/status")]


def test_proxy_mutation_without_session_is_rejected(anon_client, lab):
    response = anon_client.post(SYNC, headers={"Origin": ORIGIN, "X-CSRF-Token": "x"})
    assert response.status_code == 401
    assert lab == []


def test_explicit_wrong_write_key_is_not_replaced_by_session(anon_client, lab):
    token = _login(anon_client).json["csrf_token"]
    response = anon_client.post(SYNC, headers={"Origin": ORIGIN, "X-CSRF-Token": token,
                                               "X-Hub-Write-Key": "wrong"})
    assert response.status_code == 401
    assert lab == []


def test_other_blueprints_do_not_get_the_session_key(anon_client):
    _login(anon_client)
    response = anon_client.post("/api/campaign/missing/edit", json={}, headers={"Origin": ORIGIN})
    assert response.status_code == 401
