"""App-wide Hub write-key gate on every non-exempt mutating route (issue #423)."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time

import pytest
from flask import jsonify

from campaign_manager import create_app
from campaign_manager.utils import staff_access
from campaign_manager.utils.hub_auth import (
    STAFF_WRITE_OPERATIONS, _failure_limiter, require_hub_write_key, write_gate_exempt,
)

KEY = "gate-test-hub-write-key-of-40-characters"
HDR = {"X-Hub-Write-Key": KEY}
MUTATING = ("POST", "PUT", "PATCH", "DELETE")
HUB = "https://campaignhub.risingtidesviral.com"
PASSWORD = "team-password-1"
SERVICE_KEY = "gate-test-service-token-over-32-characters"
SLACK_SECRET = "gate-test-slack-signing-secret"

SOUND_ASSIGNMENTS = {
    "sound_assignments.replace_playlist", "sound_assignments.add_song",
    "sound_assignments.remove_song", "sound_assignments.clear_playlist",
    "sound_assignments.sync_sounds", "sound_assignments.send_to_poster", "sound_assignments.send_to_all",
}

# Test-owned inventory: every mutating endpoint the gate leaves to its own credential check.
EXEMPT = {
    "payouts.payout_lookup", "payouts.creator_dashboard", "payouts.payout_submit",
    "payouts.admin_clear_flag", "payouts.admin_links", "payouts.admin_mark_booking",
    "payouts.admin_rotate", "payouts.admin_set_destination", "payouts.admin_set_trust",
    "payout_batches.add_booking", "payout_batches.approve_batch", "payout_batches.cancel_batch",
    "payout_batches.create_batch", "payout_batches.mark_item_paid", "payout_batches.reconcile_batch",
    "payout_batches.remove_item", "payout_batches.sync_batch",
    "slack_events.slack_events", "webhooks.notion_webhook",
    "staff_auth.login", "staff_auth.logout",
} | SOUND_ASSIGNMENTS


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", KEY)
    monkeypatch.delenv("NOTION_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    _failure_limiter.reset()
    staff_access._sign_in_attempts.reset()
    yield
    _failure_limiter.reset()
    staff_access._sign_in_attempts.reset()


def _mutations(app):
    """(endpoint, method, path) for every mutating Flask rule."""
    out = []
    for rule in app.url_map.iter_rules():
        path = re.sub(r"<int:[^>]+>", "1", rule.rule)
        path = re.sub(r"<[^>]+>", "x", path)
        out += [(rule.endpoint, m, path) for m in sorted(rule.methods or ()) if m in MUTATING]
    return out


def _sentinels(app, keep=()):
    """Replace every mutating view with a sentinel so no real write, provider or scrape runs."""
    for endpoint, _m, _p in _mutations(app):
        if endpoint not in keep:
            app.view_functions[endpoint] = (lambda ep: lambda **_kw: jsonify(sentinel=ep))(endpoint)


def _code(response):
    return (response.get_json(silent=True) or {}).get("code")


def test_exemption_inventory_is_exact(app):
    mutating = {endpoint for endpoint, _m, _p in _mutations(app)}
    assert {ep for ep in mutating if write_gate_exempt(ep)} == EXEMPT
    assert len(mutating - (EXEMPT - SOUND_ASSIGNMENTS)) >= 70
    routes = {(method, endpoint) for endpoint, method, _path in _mutations(app)}
    assert all((method, ep) in routes for method, endpoints in STAFF_WRITE_OPERATIONS.items() for ep in endpoints)


@pytest.mark.parametrize("headers,status,code", [
    ({}, 401, "unauthorized"),
    ({"X-Hub-Write-Key": "wrong"}, 401, "unauthorized"),
    ({"X-Hub-Write-Key": KEY[:-1] + "\u00e9"}, 401, "unauthorized"),
    (HDR, 200, None),
])
def test_every_non_exempt_mutation_requires_the_key(app, headers, status, code):
    _sentinels(app)
    client = app.test_client()
    for endpoint, method, path in _mutations(app):
        if endpoint in EXEMPT:
            continue
        _failure_limiter.reset()
        response = client.open(path, method=method, headers=headers, json={})
        assert (response.status_code, _code(response)) == (status, code), (method, endpoint)
        if status == 200:
            assert response.get_json() == {"sentinel": endpoint}


@pytest.mark.parametrize("configured", [None, "", "   ", "short-key", "x" * 31])
def test_absent_or_short_configuration_fails_closed(app, monkeypatch, configured):
    _sentinels(app)
    if configured is None:
        monkeypatch.delenv("HUB_WRITE_KEY")
    else:
        monkeypatch.setenv("HUB_WRITE_KEY", configured)
    client = app.test_client()
    for endpoint, method, path in _mutations(app):
        if endpoint in EXEMPT:
            continue
        response = client.open(path, method=method, headers={"X-Hub-Write-Key": configured or ""}, json={})
        assert (response.status_code, _code(response)) == (503, "hub_write_unconfigured"), endpoint


def test_exempt_mutations_never_see_the_gate(app, monkeypatch):
    _sentinels(app)
    monkeypatch.delenv("HUB_WRITE_KEY")
    client = app.test_client()
    for endpoint, method, path in _mutations(app):
        if endpoint in EXEMPT:
            response = client.open(path, method=method, json={})
            if endpoint in SOUND_ASSIGNMENTS:
                assert response.status_code == 503, endpoint
                assert response.get_json() == {"error": "Sound Assignments is not configured."}
            else:
                assert response.get_json() == {"sentinel": endpoint}, endpoint


@pytest.mark.parametrize("configured", [None, "", "   ", "short-key", "x" * 31, KEY])
def test_sound_assignments_mutations_keep_their_own_gate(app, monkeypatch, configured):
    _sentinels(app)
    if configured is None:
        monkeypatch.delenv("HUB_WRITE_KEY")
    else:
        monkeypatch.setenv("HUB_WRITE_KEY", configured)
    client = app.test_client()
    routes = [(ep, method, path) for ep, method, path in _mutations(app) if ep in SOUND_ASSIGNMENTS]
    assert {ep for ep, _method, _path in routes} == SOUND_ASSIGNMENTS
    for endpoint, method, path in routes:
        for headers in ({}, {"X-Hub-Write-Key": "wrong"}, {"X-Hub-Write-Key": "é"}, HDR):
            response = client.open(path, method=method, headers=headers, json={})
            if configured != KEY:
                assert response.status_code == 503, endpoint
                assert response.get_json() == {"error": "Sound Assignments is not configured."}
            elif headers != HDR:
                assert response.status_code == 401, endpoint
                assert response.get_json() == {"error": "Operator login required."}
            else:
                assert response.status_code == 200, endpoint
                assert response.get_json() == {"sentinel": endpoint}


def test_repeated_failures_are_rate_limited(app):
    _sentinels(app)
    client = app.test_client()
    statuses = [client.post("/api/inbox", headers={"X-Hub-Write-Key": "wrong"}).status_code for _ in range(11)]
    assert statuses == [401] * 10 + [429]
    assert client.post("/api/inbox", headers=HDR).status_code == 200


def test_safe_reads_and_options_stay_open(app):
    _sentinels(app)
    client = app.test_client()
    assert client.options("/api/campaign/create").status_code == 200
    assert client.options("/api/trackers/x").status_code == 200
    assert client.get("/health").status_code in (200, 503)
    assert _code(client.get("/api/campaigns")) != "unauthorized"


def test_exempt_routes_keep_their_own_credentials(app, monkeypatch):
    """Real handlers: each exempt route still answers its own check, not the gate's."""
    client = app.test_client()
    notion = client.post("/api/webhooks/notion", json={})
    assert (notion.status_code, _code(notion)) == (503, "notion_webhook_unconfigured")
    monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "n" * 40)
    wrong = client.post("/api/webhooks/notion", json={}, headers={"X-Notion-Webhook-Secret": "bad"})
    assert (wrong.status_code, _code(wrong)) == (401, "unauthorized")

    app.config["SLACK_SIGNING_SECRET"] = ""
    assert client.post("/api/webhooks/slack/events", json={}).status_code == 503
    app.config["SLACK_SIGNING_SECRET"] = SLACK_SECRET
    assert client.post("/api/webhooks/slack/events", json={}).status_code == 401
    body = json.dumps({"type": "url_verification", "challenge": "c-1"})
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(SLACK_SECRET.encode(), f"v0:{ts}:{body}".encode(), hashlib.sha256).hexdigest()
    signed = client.post("/api/webhooks/slack/events", data=body, content_type="application/json",
                         headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig})
    assert signed.status_code == 200 and "c-1" in signed.get_data(as_text=True)

    app.config["PAYOUT_ADMIN_KEY"] = ""
    for path in ("/api/payouts/admin/links", "/api/payouts/admin/batches"):
        admin = client.post(path, json={})
        assert (admin.status_code, _code(admin)) == (503, "payout_admin_unconfigured"), path
    lookup = client.post("/api/payout/lookup", json={})
    assert _code(lookup) not in ("unauthorized", "hub_write_unconfigured")
    assert client.post("/api/auth/login", json={}).status_code == 404  # sign-in disabled here
    assert client.post("/api/auth/logout").status_code == 200


@pytest.fixture
def staff_app(db):
    app = create_app({
        "DATABASE_URL": "", "TESTING": True, "SCHEDULER_ENABLED": False,
        "HUB_STAFF_AUTH_ENABLED": True, "HUB_STAFF_PASSWORD": PASSWORD,
        "HUB_STAFF_SERVICE_GRANTS": json.dumps({
            "poster": {"key": SERVICE_KEY, "operations": ["POST inbox.inbox_add"]},
        }),
        "HUB_STAFF_OPEN_OPERATIONS": json.dumps(["POST inbox.inbox_dismiss"]),
        "SLACK_SIGNING_SECRET": SLACK_SECRET,
    })
    _sentinels(app, keep={"staff_auth.login", "staff_auth.logout"})
    app.view_functions["inbox.inbox_add"] = require_hub_write_key(app.view_functions["inbox.inbox_add"])
    return app


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/campaign/x/edit", {"completion_status": "completed"}),
    ("POST", "/api/campaign/x/creator/add", {}), ("POST", "/api/inbox", {}),
    ("PATCH", "/api/library/creators/x", {}), ("POST", "/api/campaign/x/outreach/add", {}),
    ("POST", "/api/tracker-groups", {}),
    ("PATCH", "/api/trackers/x", {"group_id": 1}),
    ("PATCH", "/api/trackers/x", {"campaign_slug": "x"}),
])
def test_staff_sign_in_answers_before_the_gate(staff_app, monkeypatch, method, path, body):
    client = staff_app.test_client()
    client.set_cookie("rt_hub_session", "forged.value", domain="campaignhub.risingtidesviral.com")
    for headers in ({}, HDR):
        anon = client.post("/api/inbox", base_url=HUB, headers={"Origin": HUB, **headers})
        assert anon.status_code == 401 and anon.headers["X-Hub-Auth"] == "sign-in"

    login = client.post("/api/auth/login", base_url=HUB, headers={"Origin": HUB},
                        json={"email": "john@risingtidesent.com", "password": PASSWORD})
    assert login.status_code == 200
    keyless = client.open(path, method=method, base_url=HUB, headers={"Origin": HUB}, json=body)
    assert keyless.status_code == 200 and "sentinel" in keyless.json
    assert KEY not in keyless.get_data(as_text=True) and KEY not in str(keyless.headers)
    for headers in ({}, {"Origin": "https://evil.test"}, {"Origin": HUB, "Sec-Fetch-Site": "cross-site"}):
        assert client.post("/api/inbox", base_url=HUB, headers={**headers, **HDR}).status_code == 403
    for supplied in ("", "wrong", KEY[:-1] + "\u00e9"):
        wrong = client.post("/api/inbox", base_url=HUB, headers={"Origin": HUB, "X-Hub-Write-Key": supplied})
        assert (wrong.status_code, _code(wrong)) == (401, "unauthorized")
    assert client.post("/api/inbox", base_url=HUB, headers={"Origin": HUB, **HDR}).json == {
        "sentinel": "inbox.inbox_add"}
    for configured in ("", "short-key"):
        monkeypatch.setenv("HUB_WRITE_KEY", configured)
        unavailable = client.post("/api/inbox", base_url=HUB, headers={"Origin": HUB})
        assert (unavailable.status_code, _code(unavailable)) == (503, "hub_write_unconfigured")
    assert client.post("/api/auth/logout", base_url=HUB).status_code == 200


def test_staff_browser_forwarding_excludes_server_operations(staff_app):
    client = staff_app.test_client()
    assert client.post("/api/auth/login", base_url=HUB, headers={"Origin": HUB},
                       json={"email": "john@risingtidesent.com", "password": PASSWORD}).status_code == 200
    for method, path, body in (
        ("POST", "/api/cron/trigger", {}), ("POST", "/api/migrate/campaign-full", {}),
        ("PUT", "/api/campaign/x/internal-captions", {}), ("POST", "/api/trackers/sync-status", {}),
        *(("PATCH", "/api/trackers/x", value) for value in ({"name": "new"}, {"name": "new", "group_id": 1}, {}, [], {"unknown": 1})),
    ):
        response = client.open(path, method=method, base_url=HUB, headers={"Origin": HUB}, json=body)
        assert (response.status_code, _code(response)) == (401, "unauthorized"), (path, body)


def test_staff_session_cannot_substitute_sound_assignments_key(staff_app, monkeypatch):
    endpoint = "sound_assignments.get_status"
    staff_app.view_functions[endpoint] = lambda: jsonify(sentinel=endpoint)
    client = staff_app.test_client()
    routes = [(ep, method, path) for ep, method, path in _mutations(staff_app) if ep in SOUND_ASSIGNMENTS]
    routes += [(endpoint, method, "/api/sound-assignments/status") for method in ("GET", "HEAD", "OPTIONS")]
    for headers in ({}, HDR):
        response = client.post("/api/sound-assignments/sync", base_url=HUB,
                               headers={"Origin": HUB, **headers})
        assert response.status_code == 401 and response.headers["X-Hub-Auth"] == "sign-in"
    assert client.post("/api/auth/login", base_url=HUB, headers={"Origin": HUB},
                       json={"email": "john@risingtidesent.com", "password": PASSWORD}).status_code == 200
    for ep, method, path in routes:
        for headers in ({}, {"X-Hub-Write-Key": "wrong"}, {"X-Hub-Write-Key": "é"}):
            response = client.open(path, method=method, base_url=HUB,
                                   headers={"Origin": HUB, **headers}, json={})
            assert response.status_code == 401 and "X-Hub-Auth" not in response.headers, ep
            if method != "HEAD":
                assert response.get_json() == {"error": "Operator login required."}
        response = client.open(path, method=method, base_url=HUB, headers={"Origin": HUB, **HDR}, json={})
        assert response.status_code == 200, ep
        if method not in {"HEAD", "OPTIONS"}:
            assert response.get_json() == {"sentinel": ep}
    assert client.post("/api/sound-assignments/sync", base_url=HUB,
                       headers={"Origin": "https://evil.test", **HDR}).status_code == 403
    monkeypatch.delenv("HUB_WRITE_KEY")
    response = client.post("/api/sound-assignments/sync", base_url=HUB, headers={"Origin": HUB, **HDR})
    assert response.status_code == 503
    assert response.get_json() == {"error": "Sound Assignments is not configured."}


def test_service_grants_still_need_the_key_and_stay_scoped(staff_app):
    client = staff_app.test_client()
    bearer = {"Authorization": f"Bearer {SERVICE_KEY}"}
    keyless = client.post("/api/inbox", base_url=HUB, headers=bearer)
    assert (keyless.status_code, _code(keyless)) == (401, "unauthorized")
    assert client.post("/api/inbox", base_url=HUB, headers={**bearer, **HDR}).status_code == 200
    ungranted = client.post("/api/internal/creators", base_url=HUB, headers={**bearer, **HDR})
    assert ungranted.status_code == 401 and ungranted.headers["X-Hub-Auth"] == "sign-in"
    opened = client.post("/api/inbox/x/dismiss", base_url=HUB)
    assert (opened.status_code, _code(opened)) == (401, "unauthorized")
