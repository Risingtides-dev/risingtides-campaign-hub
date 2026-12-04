"""Security tests: Notion webhook secret guard.

Proves that rejected calls (wrong secret, missing secret, unconfigured env var)
never create a campaign and never appear in GET /api/campaigns.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

_REAL_SECRET = "b" * 32


@pytest.fixture(autouse=True)
def _set_notion_webhook_secret(monkeypatch):
    monkeypatch.setenv("NOTION_WEBHOOK_SECRET", _REAL_SECRET)


def _campaign_slugs(client):
    resp = client.get("/api/campaigns?include_finished=true")
    assert resp.status_code == 200
    return {c["slug"] for c in resp.get_json()}


class TestNotionWebhookSecretGuard:
    def test_missing_header_returns_401(self, client):
        resp = client.post("/api/webhooks/notion", json={"artist": "X", "song": "Y"})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"

    def test_wrong_header_returns_401(self, client):
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "X", "song": "Y"},
            headers={"X-Notion-Webhook-Secret": "wrong" + "x" * 27},
        )
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "unauthorized"

    def test_missing_header_creates_no_campaign(self, client, db):
        client.post("/api/webhooks/notion", json={"artist": "Ghost", "song": "Track"})
        assert "ghost_track" not in _campaign_slugs(client)

    def test_wrong_header_creates_no_campaign(self, client, db):
        client.post(
            "/api/webhooks/notion",
            json={"artist": "Ghost", "song": "Track"},
            headers={"X-Notion-Webhook-Secret": "not-the-secret" + "x" * 20},
        )
        assert "ghost_track" not in _campaign_slugs(client)

    def test_unconfigured_env_returns_503(self, client, monkeypatch):
        monkeypatch.delenv("NOTION_WEBHOOK_SECRET", raising=False)
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "X", "song": "Y"},
            headers={"X-Notion-Webhook-Secret": _REAL_SECRET},
        )
        assert resp.status_code == 503
        assert resp.get_json()["code"] == "notion_webhook_unconfigured"

    def test_short_secret_env_returns_503(self, client, monkeypatch):
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "short")
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "X", "song": "Y"},
            headers={"X-Notion-Webhook-Secret": "short"},
        )
        assert resp.status_code == 503
        assert resp.get_json()["code"] == "notion_webhook_unconfigured"

    def test_unconfigured_creates_no_campaign(self, client, db, monkeypatch):
        monkeypatch.delenv("NOTION_WEBHOOK_SECRET", raising=False)
        client.post(
            "/api/webhooks/notion",
            json={"artist": "Ghost", "song": "Track"},
            headers={"X-Notion-Webhook-Secret": _REAL_SECRET},
        )
        assert "ghost_track" not in _campaign_slugs(client)

    def test_correct_secret_allows_creation(self, client, db):
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "Allowed", "song": "Track"},
            headers={"X-Notion-Webhook-Secret": _REAL_SECRET},
        )
        assert resp.status_code == 201
        assert "allowed_track" in _campaign_slugs(client)

    def test_31_char_secret_fails_closed(self, client, monkeypatch):
        """Exactly 31 chars (one short) must be treated as unconfigured."""
        monkeypatch.setenv("NOTION_WEBHOOK_SECRET", "c" * 31)
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "X", "song": "Y"},
            headers={"X-Notion-Webhook-Secret": "c" * 31},
        )
        assert resp.status_code == 503

    def test_32_char_secret_is_accepted(self, client, db):
        """Exactly 32 chars is the minimum valid length."""
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "Min", "song": "Secret"},
            headers={"X-Notion-Webhook-Secret": _REAL_SECRET},
        )
        assert resp.status_code == 201
