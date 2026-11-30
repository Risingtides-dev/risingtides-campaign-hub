import base64
import hashlib
import hmac
import json
import time

import pytest

from campaign_manager import create_app


PASSWORD = "test-staff-password-with-over-32-characters"
SERVICE_KEY = "test-service-token-with-over-32-characters"
SLACK_SECRET = "test-slack-signing-secret"
ORIGINS = (
    "https://campaignhub.risingtidesviral.com",
    "https://staff-direct.example.test",
)
BASIC = {"Authorization": "Basic " + base64.b64encode(f"staff:{PASSWORD}".encode()).decode()}
SERVICE = {"Authorization": f"Bearer {SERVICE_KEY}"}


@pytest.fixture
def staff_app(db, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>Campaign Hub</html>")
    monkeypatch.setattr("campaign_manager.FRONTEND_DIST", tmp_path)
    return create_app({
        "DATABASE_URL": "",
        "TESTING": True,
        "SCHEDULER_ENABLED": False,
        "HUB_STAFF_AUTH_ENABLED": True,
        "HUB_STAFF_PASSWORD": PASSWORD,
        "HUB_STAFF_SERVICE_GRANTS": json.dumps({
            "posting-reader": {"key": SERVICE_KEY, "operations": ["GET campaigns.list_campaigns"]},
        }),
        "SLACK_SIGNING_SECRET": SLACK_SECRET,
    })


@pytest.mark.parametrize("origin", ORIGINS)
def test_staff_routes_require_authentication_on_every_hostname(staff_app, origin):
    client = staff_app.test_client()
    for path in ("/api/campaigns", "/api/inbox", "/api/cron/status", "/api/webhooks/slack/debug"):
        response = client.get(path, base_url=origin)
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/", base_url=origin).headers["WWW-Authenticate"].startswith("Basic ")
    assert client.get("/", base_url=origin, headers=BASIC).status_code == 200
    assert client.get("/api/campaigns", base_url=origin, headers=BASIC).status_code == 200
    assert client.get("/health", base_url=origin).status_code == 200
    assert client.get("/creator", base_url=origin).status_code == 200
    assert client.post("/api/creator/dashboard", base_url=origin, json={}).status_code != 401


def test_service_token_is_scoped_and_cannot_be_passed_in_url(staff_app):
    client = staff_app.test_client()
    assert client.get("/api/campaigns", headers=SERVICE).status_code == 200
    assert client.head("/api/campaigns", headers=SERVICE).status_code == 200
    assert client.get("/api/campaigns", query_string={"api_key": SERVICE_KEY}).status_code == 401
    assert client.get("/api/inbox", headers=SERVICE).status_code == 401
    assert client.post("/api/webhooks/notion", headers=SERVICE, json={}).status_code == 401


def test_browser_writes_require_same_https_origin(staff_app):
    client = staff_app.test_client()
    origin = ORIGINS[0]
    for origin_header in (None, "https://other.example.test", "null"):
        headers = BASIC if origin_header is None else {**BASIC, "Origin": origin_header}
        denied = client.post("/api/webhooks/notion", headers=headers, json={}, base_url=origin)
        assert denied.status_code == 403
    accepted = client.post("/api/webhooks/notion", headers={**BASIC, "Origin": origin},
                           json={}, base_url=origin)
    assert accepted.status_code == 400


def test_slack_challenge_requires_valid_signature(staff_app):
    client = staff_app.test_client()
    payload = b'{"type":"url_verification","challenge":"staff-access-test"}'
    timestamp = str(int(time.time()))
    signature = "v0=" + hmac.new(
        SLACK_SECRET.encode(), b"v0:" + timestamp.encode() + b":" + payload, hashlib.sha256,
    ).hexdigest()
    path = "/api/webhooks/slack/events"
    assert client.post(path, data=payload, content_type="application/json").status_code == 401
    verified = client.post(path, data=payload, content_type="application/json", headers={
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": signature,
    })
    assert verified.status_code == 200 and verified.json == {"challenge": "staff-access-test"}
