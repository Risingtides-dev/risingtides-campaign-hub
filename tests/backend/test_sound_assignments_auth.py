"""Server-only Content Lab authentication; all upstream calls are test-owned."""
from __future__ import annotations

import pytest
import requests


KEY = "synthetic-content-lab-service-key"


@pytest.fixture(autouse=True)
def no_operator_configuration(monkeypatch):
    monkeypatch.delenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", raising=False)


@pytest.mark.parametrize(
    "method,path,upstream,body,timeout",
    [
        ("GET", "/posters", "/api/telegram/posters", None, 30),
        ("GET", "/pages", "/api/roster/", None, 30),
        ("GET", "/sounds?active_only=false", "/api/telegram/sounds?active_only=false", None, 30),
        ("GET", "/playlists", "/api/telegram/playlists", None, 30),
        ("GET", "/pages/page-1/playlist", "/api/telegram/pages/page-1/playlist", None, 30),
        ("GET", "/posters/poster-1/preview", "/api/telegram/posters/poster-1/preview", None, 30),
        ("GET", "/status", "/api/telegram/status", None, 30),
        ("PUT", "/pages/page-1/playlist", "/api/telegram/pages/page-1/playlist", {"sound_ids": ["sound-1"]}, 30),
        ("POST", "/pages/page-1/playlist/songs", "/api/telegram/pages/page-1/playlist/songs", {"sound_id": "sound-1"}, 30),
        ("DELETE", "/pages/page-1/playlist/songs/sound-1", "/api/telegram/pages/page-1/playlist/songs/sound-1", None, 30),
        ("DELETE", "/pages/page-1/playlist", "/api/telegram/pages/page-1/playlist", None, 30),
        ("POST", "/sync", "/api/telegram/sounds/sync", None, 60),
        ("POST", "/send/poster-1", "/api/telegram/sound-assignments/send/poster-1", None, 60),
        ("POST", "/send-all", "/api/telegram/sound-assignments/send-all", None, 120),
    ],
)
def test_server_key_covers_existing_read_and_write_routes(
    app, client, monkeypatch, method, path, upstream, body, timeout
):
    app.config.update(CONTENT_LAB_URL="https://content-lab.invalid", CONTENT_LAB_HUB_API_KEY=KEY)
    calls = []

    def upstream_request(received_method, url, **options):
        calls.append((received_method, url, options))
        response = requests.Response()
        response.status_code = 201
        response.headers["Content-Type"] = "application/json"
        response._content = b'{"unchanged":true}'
        return response

    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.requests.request", upstream_request)
    response = client.open(
        "/api/sound-assignments" + path,
        method=method,
        json=body,
        headers={"X-API-Key": "browser-forgery", "Authorization": "browser-token"},
    )
    assert response.status_code == 201
    assert response.json == {"unchanged": True}
    assert KEY not in response.get_data(as_text=True)
    assert KEY not in str(response.headers)
    assert calls == [(method, "https://content-lab.invalid" + upstream, {
        "json": body, "timeout": timeout, "headers": {"X-API-Key": KEY}, "allow_redirects": False,
    })]


@pytest.mark.parametrize("method,path,timeout", [("GET", "/pages", 30), ("POST", "/sync", 60)])
def test_service_key_works_without_operator_settings(app, client, monkeypatch, method, path, timeout):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    app.config.update(TESTING=False, CONTENT_LAB_URL="https://content-lab.invalid", CONTENT_LAB_HUB_API_KEY="")
    calls = []

    def upstream_request(method, url, **options):
        calls.append(options)
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = b'[]'
        return response

    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.requests.request", upstream_request)
    response = client.open("/api/sound-assignments" + path, method=method,
                           headers={"X-API-Key": "browser-forgery"})
    assert response.status_code == 200
    assert response.json == []
    assert calls == [{"json": None, "timeout": timeout}]
    assert "Set-Cookie" not in response.headers


def test_configured_key_is_not_reflected_from_transport_error(app, client, monkeypatch, caplog):
    app.config["CONTENT_LAB_HUB_API_KEY"] = KEY

    def fail(*args, **kwargs):
        raise requests.exceptions.InvalidHeader("invalid header value: " + KEY)

    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.requests.request", fail)
    response = client.get("/api/sound-assignments/posters")
    assert response.status_code == 502
    assert response.json == {"error": "lab_unreachable", "detail": "Content Lab request failed"}
    assert KEY not in response.get_data(as_text=True)
    assert KEY not in caplog.text


@pytest.mark.parametrize("api_key,expected_requests", [(KEY, 1), ("", 2)])
def test_redirect_cannot_forward_configured_key_to_another_origin(
    app, client, monkeypatch, api_key, expected_requests
):
    source = "https://content-lab.invalid/api/telegram/posters"
    target = "https://other-origin.invalid/target"
    calls = []

    def send(adapter, prepared, **kwargs):
        calls.append((prepared.url, prepared.headers.get("X-API-Key")))
        response = requests.Response()
        response.request = prepared
        response.url = prepared.url
        response.status_code = 307 if prepared.url == source else 200
        response.headers["Content-Type"] = "application/json"
        response._content = b"{}"
        if prepared.url == source:
            response.headers["Location"] = target
        return response

    # Stub transport while preserving requests' redirect handling.
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    app.config.update(CONTENT_LAB_URL="https://content-lab.invalid", CONTENT_LAB_HUB_API_KEY=api_key)
    response = client.get("/api/sound-assignments/posters")
    assert response.status_code == (307 if api_key else 200)
    assert len(calls) == expected_requests
    assert calls[0] == (source, api_key or None)
    if not api_key:
        assert calls[1] == (target, None)
