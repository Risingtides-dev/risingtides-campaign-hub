"""Hub-key gate on sensitive and opt-in API reads (issue #422)."""
from __future__ import annotations

import re

import pytest
from flask import jsonify

from campaign_manager import create_app
from campaign_manager.utils import staff_access
from campaign_manager.utils.hub_auth import _failure_limiter, write_gate_exempt

KEY = "read-gate-test-hub-key-of-40-characters"
HDR = {"X-Hub-Write-Key": KEY}
HUBS = ("https://campaignhub.risingtidesviral.com", "https://staff-direct.example.test")
PASSWORD = "team-password-1"
ALWAYS = {
    "campaigns.api_paypal": "/api/paypal/someone",
    "campaigns.get_cobrand_raw": "/api/campaign/x/cobrand/raw",
    "slack_events.slack_debug": "/api/webhooks/slack/debug",
}
WORKER_PATHS = ("/api/campaigns", "/api/campaigns/captions", "/api/campaigns?a=1&b=2",
                "/api/campaigns/captions?cursor=x")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", KEY)
    monkeypatch.delenv("HUB_READ_KEY_REQUIRED", raising=False)
    _failure_limiter.reset()
    staff_access._sign_in_attempts.reset()
    yield
    _failure_limiter.reset()
    staff_access._sign_in_attempts.reset()


def _reads(app):
    """(endpoint, path) for every GET rule; views become sentinels so nothing leaves the process."""
    # Isolate the app-wide read gate from blueprint auth, covered by the operator
    # session tests. Keep every read in the inventory and the app-wide hooks active.
    app.before_request_funcs["sound_assignments"] = []
    out = []
    for rule in app.url_map.iter_rules():
        if "GET" in (rule.methods or ()) and rule.endpoint not in ("static", "serve_frontend"):
            path = re.sub(r"<[^>]+>", "1", rule.rule)
            app.view_functions[rule.endpoint] = (lambda ep: lambda **_kw: jsonify(sentinel=ep))(rule.endpoint)
            out.append((rule.endpoint, path))
    return out


def _code(response):
    return (response.get_json(silent=True) or {}).get("code")


@pytest.mark.parametrize("method", ["get", "head"])
def test_always_keyed_reads(app, monkeypatch, method):
    _reads(app)
    client = app.test_client()
    for endpoint, path in ALWAYS.items():
        call = getattr(client, method)
        assert call(path).status_code == 401, endpoint
        assert call(path, headers={"X-Hub-Write-Key": "wrong"}).status_code == 401, endpoint
        assert call(path, headers=HDR).status_code == 200, endpoint
    assert _code(client.get(ALWAYS["campaigns.api_paypal"])) == "unauthorized"
    for configured in (None, "short-key"):
        if configured is None:
            monkeypatch.delenv("HUB_WRITE_KEY")
        else:
            monkeypatch.setenv("HUB_WRITE_KEY", configured)
        for path in ALWAYS.values():
            response = client.get(path, headers={"X-Hub-Write-Key": configured or ""})
            assert (response.status_code, _code(response)) == (503, "hub_write_unconfigured")


def test_always_keyed_reads_ignore_the_flag(app, monkeypatch):
    _reads(app)
    client = app.test_client()
    for flag in ("0", "false", "1"):
        monkeypatch.setenv("HUB_READ_KEY_REQUIRED", flag)
        assert all(client.get(p).status_code == 401 for p in ALWAYS.values())


def test_other_reads_are_open_by_default(app):
    reads = _reads(app)
    client = app.test_client()
    open_reads = [(ep, p) for ep, p in reads if ep not in ALWAYS]
    assert len(open_reads) >= 20
    for endpoint, path in open_reads:
        assert client.get(path).get_json() == {"sentinel": endpoint}


@pytest.mark.parametrize("flag", ["1", "true", "TRUE", "yes", " yes "])
def test_opt_in_requires_key_on_other_api_reads(app, monkeypatch, flag):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", flag)
    reads = _reads(app)
    client = app.test_client()
    gated = [(ep, p) for ep, p in reads
             if p.startswith("/api/") and ep not in ALWAYS and not write_gate_exempt(ep)
             and ep != "health.health" and p not in ("/api/campaigns", "/api/campaigns/captions")]
    assert len(gated) >= 15
    for endpoint, path in gated:
        _failure_limiter.reset()
        assert client.get(path).status_code == 401, endpoint
        assert client.head(path, headers={"X-Hub-Write-Key": "wrong"}).status_code == 401, endpoint
        assert client.get(path, headers=HDR).get_json() == {"sentinel": endpoint}
        assert client.head(path, headers=HDR).status_code == 200
    # Unconfigured key fails closed.
    monkeypatch.delenv("HUB_WRITE_KEY")
    assert client.get(gated[0][1]).status_code == 503


@pytest.mark.parametrize("flag", ["0", "false", "no", "", "2"])
def test_other_flag_values_leave_reads_open(app, monkeypatch, flag):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", flag)
    reads = _reads(app)
    client = app.test_client()
    assert all(client.get(p).status_code == 200 for ep, p in reads if ep not in ALWAYS)


def test_exempt_paths_and_methods_with_flag_on(app, monkeypatch):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "1")
    reads = _reads(app)
    client = app.test_client()
    for path in WORKER_PATHS:
        assert client.get(path).status_code == 200, path
        assert client.head(path).status_code == 200, path
    # Health, own-auth reads, OPTIONS and non-read methods are outside the gate.
    assert client.get("/health").status_code in (200, 503)
    exempt = [(ep, p) for ep, p in reads if ep != "health.health" and write_gate_exempt(ep)]
    assert exempt
    for endpoint, path in exempt:
        assert client.get(path).get_json() == {"sentinel": endpoint}, endpoint
    assert client.options("/api/paypal/someone").status_code == 200
    assert client.options("/api/library/creators").status_code == 200


def test_operator_session_keeps_own_auth_with_read_gate_enabled(app, monkeypatch):
    # Use the real handler and blueprint guard, without the sentinel helper.
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "1")
    monkeypatch.delenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", raising=False)
    app.config["CONTENT_LAB_HUB_API_KEY"] = ""
    client = app.test_client()
    path = "/api/sound-assignments/session"
    for headers in ({}, HDR):
        response = client.get(path, headers=headers)
        assert (response.status_code, _code(response)) == (503, "sound_operator_unconfigured")
        assert response.headers["Cache-Control"] == "no-store"

    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "operator-password-distinct-from-hub-key")
    app.config["CONTENT_LAB_HUB_API_KEY"] = "synthetic-lab-key"
    for headers in ({}, HDR):
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.get_json() == {"authenticated": False}
        assert response.headers["Cache-Control"] == "no-store"


def test_rate_limit_applies_to_reads(app):
    _reads(app)
    client = app.test_client()
    statuses = [client.get(ALWAYS["campaigns.api_paypal"], headers={"X-Hub-Write-Key": "wrong"}).status_code
                for _ in range(11)]
    assert statuses == [401] * 10 + [429]


@pytest.mark.parametrize("host", HUBS)
def test_staff_authentication_runs_first_on_both_hostnames(db, tmp_path, monkeypatch, host):
    (tmp_path / "index.html").write_text("<html></html>")
    monkeypatch.setattr("campaign_manager.FRONTEND_DIST", tmp_path)
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "1")
    app = create_app({"DATABASE_URL": "", "TESTING": True, "SCHEDULER_ENABLED": False,
                      "HUB_STAFF_AUTH_ENABLED": True, "HUB_STAFF_PASSWORD": PASSWORD})
    reads = _reads(app)
    client = app.test_client()
    other = next(p for ep, p in reads if ep == "campaigns.api_last_rate")
    for path in (ALWAYS["campaigns.api_paypal"], other, "/api/campaigns", "/api/campaigns/captions?x=1"):
        # Signed out: staff sign-in answers, with its header, even for a valid Hub key.
        for headers in ({}, HDR):
            response = client.get(path, base_url=host, headers=headers)
            assert response.status_code == 401 and response.headers["X-Hub-Auth"] == "sign-in", path
    login = client.post("/api/auth/login", base_url=host, headers={"Origin": host},
                        json={"email": "john@risingtidesent.com", "password": PASSWORD})
    assert login.status_code == 200
    # Signed in: the session never stands in for the Hub key; Worker paths need none.
    assert client.get(ALWAYS["campaigns.api_paypal"], base_url=host).status_code == 401
    assert "X-Hub-Auth" not in client.get(other, base_url=host).headers
    assert client.get(other, base_url=host).status_code == 401
    assert client.get(other, base_url=host, headers=HDR).status_code == 200
    assert client.get(ALWAYS["campaigns.api_paypal"], base_url=host, headers=HDR).status_code == 200
    assert client.get("/api/campaigns", base_url=host).status_code == 200
    assert client.get("/api/campaigns/captions?x=1", base_url=host).status_code == 200
