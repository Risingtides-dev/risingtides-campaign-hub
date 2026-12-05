"""App-wide Hub write gate: fail-closed 503, 401, 429, self-authenticated
exemptions, always-keyed reads and the HUB_READ_KEY_REQUIRED switch."""
from __future__ import annotations

import socket
import subprocess

import pytest

from campaign_manager.models import Campaign
from campaign_manager.utils import hub_auth

FAKE_KEY = "test-key-not-real-0000000000000000"
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


@pytest.fixture(autouse=True)
def _no_outbound(monkeypatch):
    """A gate bug must not turn this test into a live call or a scrape."""
    def refuse(*_a, **_k):
        raise AssertionError("outbound call attempted during gate test")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    hub_auth._failure_limiter.reset()
    yield
    hub_auth._failure_limiter.reset()


@pytest.fixture
def seeded(db):
    with db.get_session() as s:
        s.add(Campaign(slug="live", title="Live", completion_status="none"))
        s.commit()


def _mutating_routes(app):
    adapter = app.url_map.bind("localhost")
    for rule in app.url_map.iter_rules():
        methods = sorted((rule.methods or set()) & MUTATING)
        if not methods:
            continue
        values = {}
        for arg in rule.arguments:
            conv = type(rule._converters[arg]).__name__
            values[arg] = 1 if conv == "IntegerConverter" else "x"
        path = adapter.build(rule.endpoint, values, method=methods[0])
        for method in methods:
            yield rule.endpoint, method, path


def test_every_gated_write_refuses_anonymous(app, anon_client, seeded, monkeypatch):
    # Handlers are replaced by a sentinel so an ungated route shows up
    # (status 299) without running its side effects.
    def sentinel(*_a, **_k):
        return "HANDLER_RAN", 299

    leaked = []
    checked = 0
    for endpoint, method, path in _mutating_routes(app):
        if hub_auth.self_authenticated(endpoint):
            continue
        monkeypatch.setitem(app.view_functions, endpoint, sentinel)
        hub_auth._failure_limiter.reset()
        resp = anon_client.open(path, method=method, json={})
        checked += 1
        if resp.status_code != 401 or (resp.get_json() or {}).get("code") != "unauthorized":
            leaked.append((method, path, resp.status_code))
    assert checked >= 50
    assert leaked == []


def test_self_authenticated_endpoints_are_exempt_from_the_hub_key(app):
    for endpoint in ("payouts.payout_lookup", "payouts.creator_dashboard", "payouts.payout_submit",
                     "slack_events.slack_events", "webhooks.notion_webhook",
                     "payouts.admin_links", "payout_batches.create_batch"):
        assert hub_auth.self_authenticated(endpoint), endpoint
    assert not hub_auth.self_authenticated("campaigns.create_campaign")
    assert not hub_auth.self_authenticated(None)
    registered = {r.endpoint for r in app.url_map.iter_rules()}
    assert hub_auth.SELF_AUTHENTICATED_ENDPOINTS <= registered
    assert hub_auth.ALWAYS_KEYED_READ_ENDPOINTS <= registered


def test_exempt_writes_reach_their_own_guard_not_the_hub_gate(app, anon_client, seeded):
    seen = []
    for endpoint, method, path in _mutating_routes(app):
        if not hub_auth.self_authenticated(endpoint):
            continue
        resp = anon_client.open(path, method=method, json={})
        body = resp.get_json(silent=True) or {}
        seen.append(endpoint)
        assert not (resp.status_code == 401 and body.get("code") == "unauthorized"
                    and body.get("error") == "X-Hub-Write-Key does not match."), endpoint
        if endpoint.startswith(("payout_batches.", "payouts.admin_", "slack_events.", "webhooks.")):
            assert resp.status_code >= 400, endpoint
    assert "slack_events.slack_events" in seen and "webhooks.notion_webhook" in seen


def test_gate_fails_closed_when_write_key_unset(anon_client, seeded, monkeypatch):
    monkeypatch.delenv("HUB_WRITE_KEY", raising=False)
    resp = anon_client.post("/api/campaign/create", json={"title": "X"},
                            headers={"X-Hub-Write-Key": FAKE_KEY})
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "hub_write_unconfigured"


def test_gate_fails_closed_when_write_key_short(anon_client, seeded, monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", "short")
    resp = anon_client.post("/api/campaign/create", json={"title": "X"},
                            headers={"X-Hub-Write-Key": "short"})
    assert resp.status_code == 503


def test_gate_rejects_wrong_missing_and_non_ascii_keys(anon_client, seeded):
    for headers in ({}, {"X-Hub-Write-Key": "wrong"}, {"X-Hub-Write-Key": FAKE_KEY + "x"},
                    {"X-Hub-Write-Key": "é" * 34}):
        resp = anon_client.post("/api/campaign/live/dashboard-sent", json={"sent": True},
                                headers=headers)
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"


def test_gate_rate_limits_repeated_failures(anon_client, seeded):
    statuses = [anon_client.post("/api/campaign/live/dashboard-sent", json={"sent": True},
                                 headers={"X-Hub-Write-Key": "wrong"}).status_code
                for _ in range(12)]
    assert statuses[:10] == [401] * 10
    assert statuses[10:] == [429, 429]


def test_operator_with_key_can_write(client, seeded):
    resp = client.post("/api/campaign/live/dashboard-sent", json={"sent": True})
    assert resp.status_code == 200


def test_cors_preflight_is_not_gated(anon_client):
    resp = anon_client.open("/api/campaign/create", method="OPTIONS",
                            headers={"Origin": "http://localhost",
                                     "Access-Control-Request-Method": "POST",
                                     "Access-Control-Request-Headers": "content-type,x-hub-write-key"})
    assert resp.status_code == 200


@pytest.mark.parametrize("read_gate", ["", "true"])
@pytest.mark.parametrize("path", ["/api/campaigns?include_finished=true", "/api/campaigns/captions"])
def test_worker_reads_stay_open(anon_client, seeded, monkeypatch, read_gate, path):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", read_gate)
    assert anon_client.get(path, headers={"Accept": "application/json"}).status_code == 200


def test_health_stays_open_with_read_gate(anon_client, monkeypatch):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "true")
    assert anon_client.get("/health").status_code != 401


@pytest.mark.parametrize("path", ["/api/paypal/someone", "/api/webhooks/slack/debug",
                                  "/api/campaign/live/cobrand/raw"])
def test_pii_and_debug_reads_always_need_key(anon_client, seeded, path):
    assert anon_client.get(path).status_code == 401


def test_paypal_lookup_with_key_still_works(client, seeded):
    assert client.get("/api/paypal/someone").status_code == 200


def test_read_gate_opt_in_covers_other_api_reads(anon_client, client, seeded, monkeypatch):
    assert anon_client.get("/api/campaign/live").status_code == 200  # default: reads unchanged
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "true")
    assert anon_client.get("/api/campaign/live").status_code == 401
    assert anon_client.get("/api/creators/someone").status_code == 401
    assert client.get("/api/campaign/live").status_code == 200


def test_read_gate_leaves_payout_admin_reads_to_payout_key(anon_client, monkeypatch):
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "true")
    resp = anon_client.get("/api/payouts/admin/queue")
    assert resp.get_json()["code"] in ("payout_admin_unconfigured", "unauthorized")
    assert resp.get_json().get("error") != "X-Hub-Write-Key does not match."


def test_internal_captions_fail_closed_when_key_unset(anon_client, seeded, db, monkeypatch):
    monkeypatch.delenv("HUB_WRITE_KEY", raising=False)
    resp = anon_client.put("/api/campaign/live/internal-captions",
                           json={"internal_captions": "injected", "expected": None})
    assert resp.status_code == 503
    assert db.get_campaign("live").get("internal_captions") is None
