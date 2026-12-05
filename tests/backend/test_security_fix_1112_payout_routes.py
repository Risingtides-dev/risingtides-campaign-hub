"""Hub write-key guard: proves each guarded route refuses before touching state.

Covers campaigns creator writes, inbox writes, migrate bulk writers,
creator-library POST/PATCH, sound-assignments writes, and outreach writes.
Two cases per route family:
  - 503 when HUB_WRITE_KEY is not configured (or too short)
  - 401 when the key is configured but the header is missing
"""
from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _reset_failure_limiter():
    """Reset the per-IP write-key failure limiter before each test."""
    from campaign_manager.utils.hub_auth import _failure_limiter
    _failure_limiter.reset()
    yield
    _failure_limiter.reset()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _assert_refused(resp, *, expected_status):
    assert resp.status_code == expected_status, (
        f"Expected {expected_status}, got {resp.status_code}: {resp.data}"
    )


# ---------------------------------------------------------------------------
# 503 when key is absent (before state is touched)
# ---------------------------------------------------------------------------

class TestUnconfiguredKey:
    """Every guarded route must 503 when HUB_WRITE_KEY is not set."""

    @pytest.fixture(autouse=True)
    def _clear_key(self, monkeypatch):
        monkeypatch.delenv("HUB_WRITE_KEY", raising=False)
        from campaign_manager.utils import hub_auth
        monkeypatch.setattr(hub_auth, "configured_key", lambda: "")
        yield

    def test_add_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/add", json={})
        _assert_refused(r, expected_status=503)
        assert r.get_json().get("code") == "hub_write_unconfigured"

    def test_edit_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/edit", json={})
        _assert_refused(r, expected_status=503)

    def test_toggle_paid(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/toggle-paid")
        _assert_refused(r, expected_status=503)

    def test_remove_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/remove")
        _assert_refused(r, expected_status=503)

    def test_remove_creator_by_body(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/remove", json={"username": "u"})
        _assert_refused(r, expected_status=503)

    def test_inbox_add(self, anon_client):
        r = anon_client.post("/api/inbox", json={"source": "slack"})
        _assert_refused(r, expected_status=503)

    def test_inbox_approve(self, anon_client):
        r = anon_client.post("/api/inbox/fake-id/approve", json={})
        _assert_refused(r, expected_status=503)

    def test_inbox_dismiss(self, anon_client):
        r = anon_client.post("/api/inbox/fake-id/dismiss")
        _assert_refused(r, expected_status=503)

    def test_migrate_paypal_bulk(self, anon_client):
        r = anon_client.post("/api/migrate/paypal-bulk", json={})
        _assert_refused(r, expected_status=503)

    def test_migrate_inbox_bulk(self, anon_client):
        r = anon_client.post("/api/migrate/inbox-bulk", json={})
        _assert_refused(r, expected_status=503)

    def test_migrate_internal(self, anon_client):
        r = anon_client.post("/api/migrate/internal", json={})
        _assert_refused(r, expected_status=503)

    def test_library_add_creator(self, anon_client):
        r = anon_client.post("/api/library/creators", json={"username": "u"})
        _assert_refused(r, expected_status=503)

    def test_library_patch_creator(self, anon_client):
        r = anon_client.patch("/api/library/creators/testuser", json={"slow": True})
        _assert_refused(r, expected_status=503)

    def test_sound_assignments_write(self, anon_client):
        r = anon_client.post("/api/sound-assignments/sync")
        _assert_refused(r, expected_status=503)

    def test_outreach_add(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/outreach/add", json={})
        _assert_refused(r, expected_status=503)

    def test_outreach_remove(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/outreach/remove", json={})
        _assert_refused(r, expected_status=503)

    def test_outreach_mark_sent(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/outreach/mark-sent", json={"usernames": []})
        _assert_refused(r, expected_status=503)

    def test_outreach_confirm(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/outreach/confirm", json={})
        _assert_refused(r, expected_status=503)

    def test_network_add(self, anon_client):
        r = anon_client.post("/api/network", json={"username": "u"})
        _assert_refused(r, expected_status=503)

    def test_network_edit(self, anon_client):
        r = anon_client.put("/api/network/testuser", json={})
        _assert_refused(r, expected_status=503)

    def test_network_delete(self, anon_client):
        r = anon_client.delete("/api/network/testuser")
        _assert_refused(r, expected_status=503)


# ---------------------------------------------------------------------------
# 401 when key is configured but header is absent
# ---------------------------------------------------------------------------

class TestMissingHeader:
    """Every guarded route must 401 when the key is set but not presented."""

    def test_add_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/add", json={})
        _assert_refused(r, expected_status=401)

    def test_edit_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/edit", json={})
        _assert_refused(r, expected_status=401)

    def test_toggle_paid(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/toggle-paid")
        _assert_refused(r, expected_status=401)

    def test_remove_creator(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/testuser/remove")
        _assert_refused(r, expected_status=401)

    def test_remove_creator_by_body(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/creator/remove", json={"username": "u"})
        _assert_refused(r, expected_status=401)

    def test_inbox_add(self, anon_client):
        r = anon_client.post("/api/inbox", json={"source": "slack"})
        _assert_refused(r, expected_status=401)

    def test_inbox_approve(self, anon_client):
        r = anon_client.post("/api/inbox/fake-id/approve", json={})
        _assert_refused(r, expected_status=401)

    def test_inbox_dismiss(self, anon_client):
        r = anon_client.post("/api/inbox/fake-id/dismiss")
        _assert_refused(r, expected_status=401)

    def test_migrate_paypal_bulk(self, anon_client):
        r = anon_client.post("/api/migrate/paypal-bulk", json={})
        _assert_refused(r, expected_status=401)

    def test_migrate_inbox_bulk(self, anon_client):
        r = anon_client.post("/api/migrate/inbox-bulk", json={})
        _assert_refused(r, expected_status=401)

    def test_migrate_internal(self, anon_client):
        r = anon_client.post("/api/migrate/internal", json={})
        _assert_refused(r, expected_status=401)

    def test_library_add_creator(self, anon_client):
        r = anon_client.post("/api/library/creators", json={"username": "u"})
        _assert_refused(r, expected_status=401)

    def test_library_patch_creator(self, anon_client):
        r = anon_client.patch("/api/library/creators/testuser", json={"slow": True})
        _assert_refused(r, expected_status=401)

    def test_sound_assignments_write(self, app, anon_client):
        # The proxy gate reads the app-config key; no key header or operator
        # session means 401 (operator login required).
        app.config.update(
            HUB_WRITE_KEY=os.environ["HUB_WRITE_KEY"],
            SOUND_ASSIGNMENTS_OPERATOR_PASSWORD="an-operator-password-of-at-least-32-characters",
            CONTENT_LAB_HUB_API_KEY="synthetic-content-lab-key",
        )
        r = anon_client.post("/api/sound-assignments/sync")
        _assert_refused(r, expected_status=401)

    def test_outreach_add(self, anon_client):
        r = anon_client.post("/api/campaign/test-slug/outreach/add", json={})
        _assert_refused(r, expected_status=401)

    def test_network_add(self, anon_client):
        r = anon_client.post("/api/network", json={"username": "u"})
        _assert_refused(r, expected_status=401)

    def test_network_edit(self, anon_client):
        r = anon_client.put("/api/network/testuser", json={})
        _assert_refused(r, expected_status=401)

    def test_network_delete(self, anon_client):
        r = anon_client.delete("/api/network/testuser")
        _assert_refused(r, expected_status=401)


# ---------------------------------------------------------------------------
# GET/HEAD/OPTIONS remain unguarded
# ---------------------------------------------------------------------------

class TestSafeMethodsUnguarded:
    """Safe methods must pass through the guard without a key."""

    def test_outreach_get(self, anon_client, db):
        r = anon_client.get("/api/campaign/nonexistent/outreach")
        assert r.status_code != 401
        assert r.status_code != 503

    def test_network_get(self, anon_client, db):
        r = anon_client.get("/api/network")
        assert r.status_code != 401
        assert r.status_code != 503

    def test_sound_assignments_get_is_operator_gated(self, app, anon_client):
        # Sound Assignments is the exception: its operator gate covers reads too.
        app.config["HUB_WRITE_KEY"] = os.environ["HUB_WRITE_KEY"]
        r = anon_client.get("/api/sound-assignments/status")
        # No operator password is configured in this fixture, so the gate fails closed.
        assert r.status_code == 503
