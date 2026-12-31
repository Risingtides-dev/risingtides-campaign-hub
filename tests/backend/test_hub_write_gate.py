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

# Test-owned inventory: every mutating endpoint the gate leaves to its own credential check.
EXEMPT = {
    "ugc.lookup", "ugc.accept", "ugc.history",
    "payouts.payout_lookup", "payouts.creator_dashboard", "payouts.payout_submit",
    "payouts.admin_clear_flag", "payouts.admin_links", "payouts.admin_mark_booking",
    "payouts.admin_rotate", "payouts.admin_set_destination", "payouts.admin_set_trust",
    "payout_batches.add_booking", "payout_batches.approve_batch", "payout_batches.cancel_batch",
    "payout_batches.create_batch", "payout_batches.mark_item_paid", "payout_batches.reconcile_batch",
    "payout_batches.remove_item", "payout_batches.sync_batch",
    "slack_events.slack_events", "webhooks.notion_webhook",
    "staff_auth.login", "staff_auth.logout",
    "sound_assignments.operator_login", "sound_assignments.operator_logout",
}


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
    assert len(mutating - EXEMPT) >= 70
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
        # Operator login/logout skip this gate; their blueprint gate has its own tests.
        if endpoint in EXEMPT and not endpoint.startswith("sound_assignments."):
            response = client.open(path, method=method, json={})
            assert response.get_json() == {"sentinel": endpoint}, endpoint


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


# ---------------------------------------------------------------------------
# Helper shared by the Slack exemption tests below
# ---------------------------------------------------------------------------

def _make_sig(secret: str, ts: str, body: bytes) -> str:
    base = b"v0:" + ts.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


class TestStaffAuthPrecedence:
    """Staff login and logout answer for themselves; the write gate never intercepts them."""

    def test_login_and_logout_ignore_unconfigured_write_key(self, staff_app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        client = staff_app.test_client()
        bad = client.post("/api/auth/login", base_url=HUB, headers={"Origin": HUB},
                          json={"email": "john@risingtidesent.com", "password": "wrong-password"})
        assert bad.status_code != 503 and _code(bad) != "hub_write_unconfigured"
        good = client.post("/api/auth/login", base_url=HUB, headers={"Origin": HUB},
                           json={"email": "john@risingtidesent.com", "password": PASSWORD})
        assert good.status_code == 200
        assert _code(good) != "hub_write_unconfigured"
        out = client.post("/api/auth/logout", base_url=HUB, headers={"Origin": HUB})
        assert out.status_code == 200
        assert _code(out) != "hub_write_unconfigured"

    def test_login_not_blocked_when_write_key_unset(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        client = app.test_client()
        resp = client.post("/api/auth/login", json={})
        # Staff auth disabled in the base app fixture -> 404, never the gate's 503
        assert resp.status_code == 404
        assert _code(resp) != "hub_write_unconfigured"

    def test_logout_not_blocked_when_write_key_unset(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        client = app.test_client()
        resp = client.post("/api/auth/logout")
        assert resp.status_code == 200
        assert _code(resp) != "hub_write_unconfigured"

    def test_login_and_logout_never_return_gate_503_regardless_of_key(self, app, monkeypatch):
        for configured in (None, "", "short"):
            monkeypatch.setenv("HUB_WRITE_KEY", configured) if configured is not None else monkeypatch.delenv("HUB_WRITE_KEY")
            client = app.test_client()
            assert _code(client.post("/api/auth/login", json={})) != "hub_write_unconfigured"
            assert _code(client.post("/api/auth/logout")) != "hub_write_unconfigured"


class TestSlackEventsExempt:
    """Slack events authenticate by signature, not by the Hub write key."""

    def _post(self, app, body, headers):
        return app.test_client().post("/api/webhooks/slack/events", data=body,
                                      content_type="application/json", headers=headers)

    def test_unconfigured_write_key_does_not_block_signed_events(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        app.config["SLACK_SIGNING_SECRET"] = SLACK_SECRET
        body = json.dumps({"type": "url_verification", "challenge": "c-2"}).encode()
        ts = str(int(time.time()))
        response = self._post(app, body, {"X-Slack-Request-Timestamp": ts,
                                          "X-Slack-Signature": _make_sig(SLACK_SECRET, ts, body)})
        assert response.status_code == 200 and "c-2" in response.get_data(as_text=True)

    def test_bad_signature_returns_slack_error_not_gate_error(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        app.config["SLACK_SIGNING_SECRET"] = SLACK_SECRET
        body = json.dumps({"type": "event_callback"}).encode()
        ts = str(int(time.time()))
        response = self._post(app, body, {"X-Slack-Request-Timestamp": ts,
                                          "X-Slack-Signature": _make_sig("other-secret", ts, body)})
        assert response.status_code == 401
        assert response.get_json() == {"error": "Invalid Slack signature"}
        assert _code(response) is None

    def test_unconfigured_write_key_does_not_block_slack_events(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        # SLACK_SIGNING_SECRET is already unset by _credentials; Slack returns its own 503
        client = app.test_client()
        resp = client.post("/api/webhooks/slack/events", json={})
        assert resp.status_code == 503
        data = resp.get_json()
        assert data.get("error") == "Slack signing unavailable"
        assert data.get("code") != "hub_write_unconfigured"

    def test_bad_signature_returns_slack_401_not_gate_error(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        monkeypatch.setenv("SLACK_SIGNING_SECRET", SLACK_SECRET)
        client = app.test_client()
        body = b'{"type":"event_callback"}'
        ts = str(int(time.time()))
        bad_sig = "v0=" + "a" * 64
        resp = client.post(
            "/api/webhooks/slack/events", data=body, content_type="application/json",
            headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": bad_sig},
        )
        assert resp.status_code == 401
        data = resp.get_json()
        assert data.get("error") == "Invalid Slack signature"
        assert data.get("code") != "hub_write_unconfigured"

    def test_valid_signature_passes_gate_with_unconfigured_write_key(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        monkeypatch.setenv("SLACK_SIGNING_SECRET", SLACK_SECRET)
        client = app.test_client()
        body = json.dumps({"type": "url_verification", "challenge": "ch-99"}).encode()
        ts = str(int(time.time()))
        sig = _make_sig(SLACK_SECRET, ts, body)
        resp = client.post(
            "/api/webhooks/slack/events", data=body, content_type="application/json",
            headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig},
        )
        assert resp.status_code == 200
        assert resp.get_json().get("challenge") == "ch-99"


class TestNotionWebhookExempt:
    """The Notion webhook keeps its own shared-secret check, independent of the write gate."""

    def test_not_blocked_by_write_gate(self, app, monkeypatch):
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "n" * 40)
        response = app.test_client().post("/api/webhooks/notion", json={},
                                          headers={"X-Notion-Webhook-Secret": "wrong"})
        assert (response.status_code, _code(response)) == (401, "unauthorized")
        assert response.get_json().get("error") != "hub_write_unconfigured"

    def test_unconfigured_write_key_still_enforces_notion_secret(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "n" * 40)
        client = app.test_client()
        missing = client.post("/api/webhooks/notion", json={})
        assert (missing.status_code, _code(missing)) == (401, "unauthorized")
        wrong = client.post("/api/webhooks/notion", json={}, headers={"X-Notion-Webhook-Secret": "bad"})
        assert (wrong.status_code, _code(wrong)) == (401, "unauthorized")
        monkeypatch.delenv("NOTION_WEBHOOK_SECRET")
        unconfigured = client.post("/api/webhooks/notion", json={})
        assert (unconfigured.status_code, _code(unconfigured)) == (503, "notion_webhook_unconfigured")

    def test_unconfigured_write_key_yields_notion_unconfigured_not_gate_error(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        # NOTION_WEBHOOK_SECRET is already unset by _credentials
        client = app.test_client()
        resp = client.post("/api/webhooks/notion", json={})
        assert resp.status_code == 503
        assert _code(resp) == "notion_webhook_unconfigured"

    def test_unconfigured_write_key_wrong_notion_secret_returns_401(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "n" * 40)
        client = app.test_client()
        resp = client.post("/api/webhooks/notion", json={},
                           headers={"X-Notion-Webhook-Secret": "wrong" + "x" * 35})
        assert resp.status_code == 401
        assert _code(resp) == "unauthorized"

    def test_notion_webhook_code_is_never_hub_write_unconfigured(self, app, monkeypatch):
        for configured in (None, "", "short"):
            monkeypatch.setenv("HUB_WRITE_KEY", configured) if configured is not None else monkeypatch.delenv("HUB_WRITE_KEY")
            client = app.test_client()
            resp = client.post("/api/webhooks/notion", json={})
            assert _code(resp) != "hub_write_unconfigured", f"gate leaked for HUB_WRITE_KEY={configured!r}"


_SENTINEL = "/api/inbox"
_SENTINEL_METHOD = "post"
_PUT_ROUTE = "/api/campaign/x/internal-captions"


class TestKeyValidation:
    @pytest.fixture(autouse=True)
    def _sentinel_app(self, app):
        _sentinels(app)
        return app

    def _send(self, app, headers=None):
        return getattr(app.test_client(), _SENTINEL_METHOD)(_SENTINEL, headers=headers or {}, json={})

    def test_unset_key_answers_503(self, app, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY")
        response = self._send(app, HDR)
        assert (response.status_code, _code(response)) == (503, "hub_write_unconfigured")

    def test_31_char_key_answers_503(self, app, monkeypatch):
        short = "k" * 31
        monkeypatch.setenv("HUB_WRITE_KEY", short)
        response = self._send(app, {"X-Hub-Write-Key": short})
        assert (response.status_code, _code(response)) == (503, "hub_write_unconfigured")

    def test_32_char_key_is_accepted(self, app, monkeypatch):
        exact = "k" * 32
        monkeypatch.setenv("HUB_WRITE_KEY", exact)
        response = self._send(app, {"X-Hub-Write-Key": exact})
        assert response.status_code == 200
        assert response.get_json() == {"sentinel": "inbox.inbox_add"}

    def test_wrong_key_answers_401(self, app):
        response = self._send(app, {"X-Hub-Write-Key": "wrong"})
        assert (response.status_code, _code(response)) == (401, "unauthorized")

    def test_missing_header_answers_401(self, app):
        response = self._send(app)
        assert (response.status_code, _code(response)) == (401, "unauthorized")

    def test_non_ascii_header_answers_401(self, app):
        response = self._send(app, {"X-Hub-Write-Key": KEY[:-1] + "\u00e9"})
        assert (response.status_code, _code(response)) == (401, "unauthorized")

    def test_correct_key_passes_the_gate(self, app):
        response = self._send(app, HDR)
        assert response.status_code == 200
        assert response.get_json() == {"sentinel": "inbox.inbox_add"}


class TestRateLimiting:
    @pytest.fixture(autouse=True)
    def _sentinel_app(self, app):
        _sentinels(app)
        return app

    def test_eleventh_failure_from_one_ip_answers_429(self, app):
        client = app.test_client()
        send = getattr(client, _SENTINEL_METHOD)
        statuses = [send(_SENTINEL, headers={"X-Hub-Write-Key": "wrong"}).status_code for _ in range(11)]
        assert statuses == [401] * 10 + [429]

    def test_correct_key_still_passes_after_limit(self, app):
        client = app.test_client()
        send = getattr(client, _SENTINEL_METHOD)
        for _ in range(11):
            send(_SENTINEL, headers={"X-Hub-Write-Key": "wrong"})
        assert send(_SENTINEL, headers=HDR).status_code == 200


class TestOptionsUnblocked:
    @pytest.mark.parametrize("path", [_SENTINEL, _PUT_ROUTE])
    def test_options_is_never_blocked_by_the_gate(self, app, monkeypatch, path):
        _sentinels(app)
        monkeypatch.delenv("HUB_WRITE_KEY")
        response = app.test_client().options(path)
        assert response.status_code not in (401, 403, 429, 503)
        assert _code(response) not in ("unauthorized", "hub_write_unconfigured")
