"""Browser authentication uses test-owned credentials and upstream responses."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
import requests

from campaign_manager import create_app
from campaign_manager.blueprints import sound_assignments


PREFIX = "/api/sound-assignments"
PASSWORD = "synthetic-operator-password-0123456789"
ORIGIN = {"Origin": "http://localhost"}


@pytest.fixture(autouse=True)
def operator_config(app, monkeypatch):
    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", PASSWORD)
    app.config.update(CONTENT_LAB_HUB_API_KEY="synthetic-lab-key", IS_RAILWAY=False)


@pytest.fixture(autouse=True)
def upstream(monkeypatch):
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response._content = b'{"ok":true}'
    upstream = Mock(return_value=response)
    monkeypatch.setattr(sound_assignments.requests, "request", upstream)
    return upstream


def login(client, headers=ORIGIN, password=PASSWORD):
    return client.post(PREFIX + "/login", json={"password": password}, headers=headers)


def test_browser_session_requires_origin_and_csrf(anon_client, upstream):
    assert anon_client.get(PREFIX + "/pages").status_code == 401
    assert anon_client.post(PREFIX + "/sync", headers=ORIGIN).status_code == 401
    # /session always answers so a reload can discover whether a cookie is still live.
    signed_out = anon_client.get(PREFIX + "/session")
    assert signed_out.status_code == 200
    assert signed_out.json == {"authenticated": False}
    assert "csrf_token" not in signed_out.json
    with anon_client.session_transaction() as state:
        state["before_login"] = True

    response = login(anon_client)
    assert response.status_code == 200
    csrf = response.json["csrf_token"]
    assert csrf and response.json["authenticated"] is True
    cookie = response.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("HttpOnly", "SameSite=Strict", "Expires="))
    assert "; Secure" not in cookie
    with anon_client.session_transaction() as state:
        assert state.permanent and "before_login" not in state
    assert anon_client.get(PREFIX + "/session").json == response.json

    assert anon_client.get(PREFIX + "/pages").json == {"ok": True}
    headers = {**ORIGIN, "X-CSRF-Token": csrf}
    assert anon_client.post(PREFIX + "/sync", headers=ORIGIN).status_code == 403
    assert anon_client.post(PREFIX + "/sync", headers={**headers, "X-CSRF-Token": "wrong"}).status_code == 403
    assert anon_client.post(PREFIX + "/sync", headers={**headers, "Origin": "http://elsewhere"}).status_code == 403
    assert anon_client.post(PREFIX + "/sync", headers={"X-CSRF-Token": csrf}).status_code == 403
    assert anon_client.post(PREFIX + "/sync", headers=headers).json == {"ok": True}
    assert [call.args[0] for call in upstream.call_args_list] == ["GET", "POST"]
    assert upstream.call_args.kwargs["headers"] == {"X-API-Key": "synthetic-lab-key"}

    assert anon_client.post(PREFIX + "/logout", headers=ORIGIN).status_code == 403
    assert anon_client.post(PREFIX + "/logout", headers=headers).json == {"authenticated": False}
    assert anon_client.get(PREFIX + "/pages").status_code == 401


def test_session_endpoint_restores_csrf_token(anon_client):
    response = login(anon_client)
    assert response.status_code == 200
    login_csrf = response.json["csrf_token"]

    session_response = anon_client.get(PREFIX + "/session")
    assert session_response.status_code == 200
    assert session_response.json == {"authenticated": True, "csrf_token": login_csrf}

    headers = {"Sec-Fetch-Site": "same-origin", "X-CSRF-Token": login_csrf}
    post_response = anon_client.post(PREFIX + "/pages/p1/playlist/songs",
                                     json={"sound_id": "s1"}, headers=headers)
    assert post_response.status_code == 200


def test_session_token_not_cached_and_cleared_on_logout(anon_client):
    before_login = anon_client.get(PREFIX + "/session")
    assert before_login.headers.get("Cache-Control") == "no-store"

    response = login(anon_client)
    assert response.status_code == 200
    csrf = response.json["csrf_token"]

    after_login = anon_client.get(PREFIX + "/session")
    assert after_login.headers.get("Cache-Control") == "no-store"
    assert after_login.json["authenticated"] is True

    headers = {**ORIGIN, "X-CSRF-Token": csrf}
    logout_response = anon_client.post(PREFIX + "/logout", headers=headers)
    assert logout_response.status_code == 200

    after_logout = anon_client.get(PREFIX + "/session")
    assert after_logout.status_code == 200
    assert after_logout.json == {"authenticated": False}
    assert "csrf_token" not in after_logout.json


@pytest.mark.parametrize("headers", [
    {}, {"Sec-Fetch-Site": "same-site"}, {"Origin": "http://localhost/"},
    {"Origin": "https://elsewhere", "Sec-Fetch-Site": "same-origin"},
])
def test_login_rejects_unproven_origin(anon_client, monkeypatch, headers):
    limiter = Mock()
    monkeypatch.setattr(sound_assignments, "_check_operator_login", limiter)
    assert login(anon_client, headers).status_code == 403
    limiter.assert_not_called()


def test_railway_expects_https_and_accepts_fetch_site_fallback(app, anon_client):
    app.config["IS_RAILWAY"] = True
    assert login(anon_client).status_code == 403
    first = login(anon_client, {"Origin": "https://localhost"})
    assert first.status_code == 200
    second = login(anon_client, {"Sec-Fetch-Site": "same-origin"})
    assert second.status_code == 200
    assert first.json["csrf_token"] != second.json["csrf_token"]


@pytest.mark.parametrize("setting,value", [
    ("HUB_WRITE_KEY", None), ("HUB_WRITE_KEY", "short"), ("SECRET_KEY", "  "),
    ("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", None), ("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "short"),
    ("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "reuse"), ("CONTENT_LAB_HUB_API_KEY", ""),
])
def test_browser_configuration_fails_closed(app, anon_client, upstream, monkeypatch, setting, value):
    if setting == "CONTENT_LAB_HUB_API_KEY":
        app.config[setting] = value
    elif value is None:
        monkeypatch.delenv(setting, raising=False)
    else:
        monkeypatch.setenv(setting, sound_assignments.configured_key() if value == "reuse" else value)
    if setting == "SECRET_KEY":
        app.testing = False

    assert login(anon_client).status_code == 503
    assert anon_client.get(PREFIX + "/pages").status_code == 503
    upstream.assert_not_called()


@pytest.mark.parametrize("result,status", [("invalid", 401), ("limited", 429), ("unavailable", 503)])
def test_login_maps_limiter_results(anon_client, monkeypatch, result, status):
    limiter = Mock(return_value=result)
    monkeypatch.setattr(sound_assignments, "_check_operator_login", limiter)
    response = login(anon_client, password="wrong")
    assert response.status_code == status
    assert "Set-Cookie" not in response.headers
    limiter.assert_called_once_with("wrong")


def test_cookie_without_csrf_cannot_mutate(anon_client, upstream):
    with anon_client.session_transaction() as state:
        state["sound_operator"] = True
    assert anon_client.post(PREFIX + "/sync", headers=ORIGIN).status_code == 401
    upstream.assert_not_called()


@pytest.mark.parametrize("testing,debug,railway,secure", [
    (True, False, False, False), (False, True, False, False),
    (False, False, False, True), (True, True, True, True),
])
def test_factory_cookie_security(testing, debug, railway, secure):
    app = create_app({"DATABASE_URL": "", "SCHEDULER_ENABLED": False,
                      "TESTING": testing, "DEBUG": debug, "IS_RAILWAY": railway})
    assert app.config["SESSION_COOKIE_SECURE"] is secure
    assert app.permanent_session_lifetime == timedelta(minutes=30)
