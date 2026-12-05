"""Tests for the global write-gate before_request hook (install_write_gate).

Verifies:
- Every mutating route (POST/PUT/PATCH/DELETE) is blocked without the write key.
- Exempt endpoints with their own independent auth bypass the write gate.
- Key validation edge cases: wrong key, non-ASCII, absent/short configuration.
- Rate limiting: 10 per-IP failures within 600 s → 429.
- OPTIONS is never blocked by the write gate.
- Staff sign-in response precedence: staff_auth.* endpoints return their own
  responses regardless of write-gate configuration.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time

import pytest


# ---------------------------------------------------------------------------
# Test-owned exemption inventory — mirrors hub_auth._WRITE_GATE_EXEMPT and
# hub_auth._WRITE_GATE_EXEMPT_PREFIXES.  If the implementation diverges, one
# of the parametrized tests below will fail, flagging the drift.
# ---------------------------------------------------------------------------

EXEMPT_EXACT = frozenset({
    "payouts.payout_lookup",
    "payouts.creator_dashboard",
    "payouts.payout_submit",
    "slack_events.slack_events",
    "webhooks.notion_webhook",
})

EXEMPT_PREFIXES = (
    "payouts.admin_",
    "payout_batches.",
    "staff_auth.",
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _is_exempt(endpoint: str) -> bool:
    if endpoint in EXEMPT_EXACT:
        return True
    return endpoint.startswith(EXEMPT_PREFIXES)


def _resolve_url(rule: str) -> str:
    """Substitute Flask URL parameters with safe placeholder values."""
    result = re.sub(r"<int:[^>]+>", "1", rule)
    result = re.sub(r"<path:[^>]+>", "testuser", result)
    result = re.sub(r"<[^>]+>", "test-param", result)
    return result


def _all_mutating_routes(app):
    """Return (endpoint, method, url) for every mutating rule in the URL map."""
    rows = []
    for rule in app.url_map.iter_rules():
        for method in sorted(rule.methods or ()):
            if method in SAFE_METHODS:
                continue
            rows.append((rule.endpoint, method, _resolve_url(rule.rule)))
    return rows


@pytest.fixture(autouse=True)
def _reset_limiter():
    from campaign_manager.utils.hub_auth import _failure_limiter
    _failure_limiter.reset()
    yield
    _failure_limiter.reset()


# ---------------------------------------------------------------------------
# Inventory parity: test's exempt set must match the implementation's
# ---------------------------------------------------------------------------

class TestExemptionInventoryParity:
    """Verify the test's hardcoded inventory is consistent with hub_auth."""

    def test_exact_exempt_set_matches_implementation(self):
        from campaign_manager.utils.hub_auth import _WRITE_GATE_EXEMPT
        assert EXEMPT_EXACT == _WRITE_GATE_EXEMPT

    def test_exempt_prefixes_match_implementation(self):
        from campaign_manager.utils.hub_auth import _WRITE_GATE_EXEMPT_PREFIXES
        assert EXEMPT_PREFIXES == _WRITE_GATE_EXEMPT_PREFIXES


# ---------------------------------------------------------------------------
# Every guarded mutating route returns 503 when the key is not configured
# ---------------------------------------------------------------------------

class TestGlobalGateGuardedRoutes:
    """Every non-exempt mutation must be blocked before the handler runs."""

    def test_all_guarded_routes_blocked_when_key_unconfigured(self, app, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        client = app.test_client()

        failures = []
        for endpoint, method, url in _all_mutating_routes(app):
            if _is_exempt(endpoint):
                continue
            resp = getattr(client, method.lower())(url, json={})
            if resp.status_code != 503:
                failures.append(
                    f"  {method} {url} ({endpoint}): "
                    f"expected 503, got {resp.status_code}"
                )
                continue
            body = resp.get_json() or {}
            if body.get("code") != "hub_write_unconfigured":
                failures.append(
                    f"  {method} {url} ({endpoint}): "
                    f"wrong code {body.get('code')!r}"
                )

        assert not failures, (
            "These routes were NOT blocked by the write gate:\n" + "\n".join(failures)
        )

    def test_all_guarded_routes_blocked_when_header_missing(self, app, monkeypatch):
        from campaign_manager.utils import hub_auth
        # Disable per-IP rate limiting so every missing-key attempt returns 401,
        # not 429 after the 10th failure.
        monkeypatch.setattr(hub_auth._failure_limiter, "allow", lambda ip: True)
        client = app.test_client()  # no key in environ_base

        failures = []
        for endpoint, method, url in _all_mutating_routes(app):
            if _is_exempt(endpoint):
                continue
            resp = getattr(client, method.lower())(url, json={})
            if resp.status_code != 401:
                failures.append(
                    f"  {method} {url} ({endpoint}): "
                    f"expected 401, got {resp.status_code}"
                )
                continue
            body = resp.get_json() or {}
            if body.get("code") != "unauthorized":
                failures.append(
                    f"  {method} {url} ({endpoint}): "
                    f"wrong code {body.get('code')!r}"
                )

        assert not failures, (
            "These routes returned unexpected status without a key:\n"
            + "\n".join(failures)
        )


# ---------------------------------------------------------------------------
# Exempt routes bypass the write gate (they may 401/503 for their own reasons)
# ---------------------------------------------------------------------------

class TestExemptRoutesBypassWriteGate:
    """Exempt endpoints must NOT return hub_write_unconfigured."""

    def test_exempt_routes_not_blocked_when_key_unconfigured(self, app, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        client = app.test_client()

        failures = []
        for endpoint, method, url in _all_mutating_routes(app):
            if not _is_exempt(endpoint):
                continue
            resp = getattr(client, method.lower())(url, json={})
            body = resp.get_json() or {}
            if body.get("code") == "hub_write_unconfigured":
                failures.append(
                    f"  {method} {url} ({endpoint}): "
                    f"write gate fired on exempt endpoint"
                )

        assert not failures, (
            "Write gate incorrectly fired on exempt endpoints:\n"
            + "\n".join(failures)
        )


# ---------------------------------------------------------------------------
# Key validation edge cases (all tested on POST /api/inbox as a sentinel)
# ---------------------------------------------------------------------------

_SENTINEL = "/api/inbox"
_SENTINEL_METHOD = "post"


class TestKeyValidation:

    def test_unset_key_returns_503(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        resp = anon_client.post(_SENTINEL, json={})
        assert resp.status_code == 503
        body = resp.get_json()
        assert body["code"] == "hub_write_unconfigured"

    def test_short_key_returns_503(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "x" * 31)
        resp = anon_client.post(_SENTINEL, json={}, headers={"X-Hub-Write-Key": "x" * 31})
        assert resp.status_code == 503
        assert resp.get_json()["code"] == "hub_write_unconfigured"

    def test_wrong_key_returns_401(self, anon_client):
        resp = anon_client.post(_SENTINEL, json={}, headers={"X-Hub-Write-Key": "wrong-key-xxxxxxxxxxxxxxxxxxxxxxxxxxx"})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"

    def test_missing_header_returns_401(self, anon_client):
        resp = anon_client.post(_SENTINEL, json={})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"

    def test_non_ascii_key_returns_401(self, anon_client):
        # Non-ASCII bytes in the header value → never matches the configured ASCII key
        resp = anon_client.post(_SENTINEL, json={}, headers={"X-Hub-Write-Key": "café-xxxxxxxxxxxxxxxxxxxxxxxxxxx"})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"

    def test_correct_key_passes_gate(self, client):
        # client fixture sends the configured key; gate passes, handler may 400/404
        resp = client.post(_SENTINEL, json={})
        assert resp.status_code not in (401, 503)

    def test_32_char_key_is_minimum_valid(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        key32 = "a" * 32
        monkeypatch.setattr(hub_auth, "configured_key", lambda: key32)
        resp = anon_client.post(_SENTINEL, json={}, headers={"X-Hub-Write-Key": key32})
        assert resp.status_code not in (503,)
        # Key matches → gate passes; handler may still reject the empty body
        assert (resp.get_json() or {}).get("code") != "hub_write_unconfigured"

    def test_31_char_key_is_too_short(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        key31 = "b" * 31
        monkeypatch.setattr(hub_auth, "configured_key", lambda: key31)
        resp = anon_client.post(_SENTINEL, json={}, headers={"X-Hub-Write-Key": key31})
        assert resp.status_code == 503
        assert resp.get_json()["code"] == "hub_write_unconfigured"


# ---------------------------------------------------------------------------
# Rate limiting: 10 per-IP failures within 600 s → 429 on the 11th attempt
# ---------------------------------------------------------------------------

class TestRateLimiting:

    def test_excessive_failures_return_429(self, anon_client):
        for _ in range(10):
            resp = anon_client.post(_SENTINEL, json={})
            assert resp.status_code == 401
        resp = anon_client.post(_SENTINEL, json={})
        assert resp.status_code == 429

    def test_correct_key_still_accepted_after_failures(self, anon_client, client):
        for _ in range(5):
            anon_client.post(_SENTINEL, json={})
        # A keyed request (from a *different* client/IP path) is unaffected.
        resp = client.post(_SENTINEL, json={})
        assert resp.status_code not in (401, 429, 503)


# ---------------------------------------------------------------------------
# OPTIONS is never blocked by the write gate
# ---------------------------------------------------------------------------

class TestOptionsUnblocked:

    def test_options_not_blocked(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        resp = anon_client.options(_SENTINEL)
        assert resp.status_code not in (401, 503)

    def test_options_on_put_route(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        resp = anon_client.options("/api/campaign/test-slug/cobrand")
        assert resp.status_code not in (401, 503)


# ---------------------------------------------------------------------------
# Staff sign-in response precedence: staff_auth.* endpoints return their own
# responses even when HUB_WRITE_KEY is not configured.
# ---------------------------------------------------------------------------

class TestStaffAuthPrecedence:

    def test_login_not_blocked_by_write_gate(self, app, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        client = app.test_client()
        resp = client.post("/api/auth/login", json={"email": "john@risingtidesent.com", "password": "pw"})
        # Must NOT be write-gate 503; the login handler (or staff_access) replies instead.
        body = resp.get_json() or {}
        assert body.get("code") != "hub_write_unconfigured"
        assert resp.status_code != 503 or body.get("code") != "hub_write_unconfigured"

    def test_logout_not_blocked_by_write_gate(self, app, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        client = app.test_client()
        resp = client.post("/api/auth/logout")
        body = resp.get_json() or {}
        assert body.get("code") != "hub_write_unconfigured"


# ---------------------------------------------------------------------------
# Slack events: exempt — Slack signature guard fires instead of write gate
# ---------------------------------------------------------------------------

class TestSlackEventsExempt:
    _SECRET = "test_slack_signing_secret_abc123x"
    _PATH = "/api/webhooks/slack/events"

    def _make_sig(self, ts: str, body: bytes) -> str:
        base = b"v0:" + ts.encode() + b":" + body
        return "v0=" + hmac.new(self._SECRET.encode(), base, hashlib.sha256).hexdigest()

    def test_slack_events_exempt_from_write_gate_unconfigured(self, anon_client, monkeypatch):
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        monkeypatch.setenv("SLACK_SIGNING_SECRET", self._SECRET)
        body = b'{"type":"url_verification","challenge":"abc"}'
        ts = str(int(time.time()))
        sig = self._make_sig(ts, body)
        resp = anon_client.post(
            self._PATH, data=body, content_type="application/json",
            headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig},
        )
        # Write gate must NOT fire (no hub_write_unconfigured); Slack sig check might return 401 or 200
        body_json = resp.get_json() or {}
        assert body_json.get("code") != "hub_write_unconfigured"

    def test_slack_events_bad_signature_returns_401_not_write_gate(self, client, monkeypatch):
        monkeypatch.setenv("SLACK_SIGNING_SECRET", self._SECRET)
        ts = str(int(time.time()))
        body = b'{"type":"event_callback"}'
        resp = client.post(
            self._PATH, data=body, content_type="application/json",
            headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": "v0=" + "a" * 64},
        )
        assert resp.status_code == 401
        # It's the Slack sig error, not the write gate error
        body_json = resp.get_json() or {}
        assert body_json.get("error") == "Invalid Slack signature"


# ---------------------------------------------------------------------------
# Notion webhook: exempt — X-Notion-Webhook-Secret guard fires instead
# ---------------------------------------------------------------------------

class TestNotionWebhookExempt:
    _SECRET = "d" * 32
    _PATH = "/api/webhooks/notion"

    def test_notion_webhook_exempt_from_write_gate(self, client, monkeypatch):
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", self._SECRET)
        # client sends the hub write key, but the webhook is exempt regardless
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        resp = client.post(self._PATH, json={"artist": "X", "song": "Y"})
        body = resp.get_json() or {}
        assert body.get("code") != "hub_write_unconfigured"

    def test_notion_webhook_unconfigured_key_still_checks_own_secret(self, client, monkeypatch):
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", self._SECRET)
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        resp = client.post(
            self._PATH, json={"artist": "X", "song": "Y"},
            headers={"X-Notion-Webhook-Secret": "wrong" + "x" * 27},
        )
        assert resp.status_code == 401
        body = resp.get_json() or {}
        assert body.get("code") == "unauthorized"
        assert body.get("code") != "hub_write_unconfigured"
