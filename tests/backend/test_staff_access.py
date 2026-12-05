import hashlib
import hmac
import json
import time

import pytest

from campaign_manager import create_app
from campaign_manager.utils import staff_access


PASSWORD = "team-password-1"
SERVICE_KEY = "test-service-token-with-over-32-characters"
SLACK_SECRET = "test-slack-signing-secret"
HUB = "https://campaignhub.risingtidesviral.com"
ORIGINS = (HUB, "https://staff-direct.example.test")
SERVICE = {"Authorization": f"Bearer {SERVICE_KEY}"}


def _config(**overrides):
    return {
        "DATABASE_URL": "",
        "TESTING": True,
        "SCHEDULER_ENABLED": False,
        "HUB_STAFF_AUTH_ENABLED": True,
        "HUB_STAFF_PASSWORD": PASSWORD,
        "HUB_STAFF_SERVICE_GRANTS": json.dumps({
            "posting-reader": {"key": SERVICE_KEY, "operations": ["GET campaigns.list_campaigns"]},
        }),
        "HUB_STAFF_OPEN_OPERATIONS": json.dumps(["GET campaigns.list_campaign_captions"]),
        "SLACK_SIGNING_SECRET": SLACK_SECRET,
        **overrides,
    }


@pytest.fixture(autouse=True)
def _reset_sign_in_limit():
    staff_access._sign_in_attempts.reset()
    yield
    staff_access._sign_in_attempts.reset()


@pytest.fixture
def frontend(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>Campaign Hub</html>")
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "Lato-Regular.woff2").write_bytes(b"font")
    monkeypatch.setattr("campaign_manager.FRONTEND_DIST", tmp_path)


@pytest.fixture
def staff_app(db, frontend):
    return create_app(_config())


def sign_in(client, email="john@risingtidesent.com", password=PASSWORD, base_url=HUB, origin=None):
    return client.post("/api/auth/login", base_url=base_url, json={"email": email, "password": password},
                       headers={"Origin": origin or base_url})


@pytest.mark.parametrize("origin", ORIGINS)
def test_staff_routes_require_sign_in_on_every_hostname(staff_app, origin):
    client = staff_app.test_client()
    for path in ("/api/campaigns", "/api/inbox", "/api/cron/status"):
        response = client.get(path, base_url=origin)
        assert response.status_code == 401
        assert response.headers["X-Hub-Auth"] == "sign-in"
        assert response.headers["Cache-Control"] == "no-store"
    # Debug reads sit behind the app-wide Hub write key, which answers first.
    assert client.get("/api/webhooks/slack/debug", base_url=origin).status_code == 401
    page = client.get("/campaign/some-slug?tab=creators", base_url=origin)
    assert page.status_code == 302
    assert page.headers["Location"] == "/login?next=%2Fcampaign%2Fsome-slug%3Ftab%3Dcreators"
    for public in ("/login", "/creator", "/payout", "/favicon.svg", "/fonts/Lato-Regular.woff2", "/health"):
        assert client.get(public, base_url=origin).status_code == 200, public
    assert client.post("/api/creator/dashboard", base_url=origin, json={}).status_code != 401


def test_company_email_and_team_password_sign_in(staff_app):
    client = staff_app.test_client()
    signed_in = sign_in(client, email="  John@RisingTidesEnt.com ")
    assert signed_in.status_code == 200 and signed_in.json == {"email": "john@risingtidesent.com"}
    cookie = signed_in.headers["Set-Cookie"]
    for flag in ("rt_hub_session=", "Secure", "HttpOnly", "SameSite=Lax", "Max-Age=604800"):
        assert flag in cookie
    assert client.get("/api/campaigns", base_url=HUB).status_code == 200
    assert client.get("/", base_url=HUB).status_code == 200
    assert client.get("/api/auth/session", base_url=HUB).json == {
        "enabled": True, "email": "john@risingtidesent.com",
    }
    client.post("/api/auth/logout", base_url=HUB)
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401
    assert client.get("/api/auth/session", base_url=HUB).json == {"enabled": True, "email": None}


@pytest.mark.parametrize("email,password,error", [
    ("john@gmail.com", PASSWORD, "Use your @risingtidesent.com email address."),
    ("john@risingtidesent.com.evil.test", PASSWORD, "Use your @risingtidesent.com email address."),
    ("not-an-email", PASSWORD, "Use your @risingtidesent.com email address."),
    ("john@risingtidesent.com", "wrong-password", "Incorrect password."),
    ("john@risingtidesent.com", "", "Incorrect password."),
])
def test_sign_in_rejects_other_domains_and_wrong_password(staff_app, email, password, error):
    client = staff_app.test_client()
    denied = sign_in(client, email=email, password=password)
    assert denied.status_code == 401 and denied.json == {"error": error}
    assert "Set-Cookie" not in denied.headers
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401


def test_sign_in_must_come_from_the_hub_page(staff_app):
    client = staff_app.test_client()
    assert sign_in(client, origin="https://other.example.test").status_code == 403
    no_origin = client.post("/api/auth/login", base_url=HUB,
                            json={"email": "john@risingtidesent.com", "password": PASSWORD})
    assert no_origin.status_code == 403


def test_sign_in_attempts_are_limited(staff_app):
    client = staff_app.test_client()
    for _ in range(10):
        assert sign_in(client, password="guess").status_code == 401
    assert sign_in(client).status_code == 429


def test_forged_or_stale_sessions_are_rejected(staff_app, db, frontend):
    client = staff_app.test_client()
    client.set_cookie("rt_hub_session", "forged.value", domain="campaignhub.risingtidesviral.com")
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401

    # A session for another domain, signed with the real key, is still refused.
    with staff_app.test_request_context():
        outsider = staff_access._serializer().dumps({"email": "x@gmail.com"})
    client.set_cookie("rt_hub_session", outsider, domain="campaignhub.risingtidesviral.com")
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401

    # Changing the team password signs everyone out.
    assert sign_in(client).status_code == 200
    rotated = create_app(_config(HUB_STAFF_PASSWORD="a-new-team-password"))
    rotated_client = rotated.test_client()
    rotated_client.set_cookie("rt_hub_session", client.get_cookie("rt_hub_session", domain="campaignhub.risingtidesviral.com").value,
                              domain="campaignhub.risingtidesviral.com")
    assert rotated_client.get("/api/campaigns", base_url=HUB).status_code == 401


def test_sessions_expire(staff_app, monkeypatch):
    client = staff_app.test_client()
    assert sign_in(client).status_code == 200
    real_time = time.time
    monkeypatch.setattr("itsdangerous.timed.time.time", lambda: real_time() + 8 * 24 * 60 * 60)
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401


def test_browser_writes_require_same_https_origin(staff_app, monkeypatch):
    _secret = "z" * 32
    monkeypatch.setenv("NOTION_WEBHOOK_SECRET", _secret)
    client = staff_app.test_client()
    assert sign_in(client).status_code == 200
    for origin_header in (None, "https://other.example.test", "null"):
        headers = {} if origin_header is None else {"Origin": origin_header}
        denied = client.post("/api/webhooks/notion", headers=headers, json={}, base_url=HUB)
        assert denied.status_code == 403
    accepted = client.post("/api/webhooks/notion",
                           headers={"Origin": HUB, "X-Notion-Webhook-Secret": _secret},
                           json={}, base_url=HUB)
    assert accepted.status_code == 400


def test_service_token_is_scoped_and_cannot_be_passed_in_url(staff_app):
    client = staff_app.test_client()
    assert client.get("/api/campaigns", headers=SERVICE).status_code == 200
    assert client.head("/api/campaigns", headers=SERVICE).status_code == 200
    assert client.get("/api/campaigns", query_string={"api_key": SERVICE_KEY}).status_code == 401
    assert client.get("/api/inbox", headers=SERVICE).status_code == 401
    assert client.post("/api/webhooks/notion", headers=SERVICE, json={}).status_code == 401


def test_open_operations_stay_reachable_and_nothing_else(staff_app, caplog):
    client = staff_app.test_client()
    with caplog.at_level("INFO", logger="campaign_manager.utils.staff_access"):
        assert client.get("/api/campaigns/captions", base_url=HUB,
                          headers={"User-Agent": "poller/1"}).status_code != 401
        client.get("/api/campaigns/captions", base_url=HUB, headers={"User-Agent": "poller/1"})
    used = [r for r in caplog.records if "open operation used" in r.getMessage()]
    assert len(used) == 1 and "GET campaigns.list_campaign_captions" in used[0].getMessage()
    assert client.get("/api/campaigns", base_url=HUB).status_code == 401
    assert client.post("/api/campaign/create", base_url=HUB, json={}).status_code == 401


def test_invalid_open_operations_fail_closed(db, frontend):
    with pytest.raises(RuntimeError, match="HUB_STAFF_OPEN_OPERATIONS"):
        create_app(_config(HUB_STAFF_OPEN_OPERATIONS=json.dumps(["GET no.such_endpoint"])))
    with pytest.raises(RuntimeError, match="HUB_STAFF_OPEN_OPERATIONS"):
        create_app(_config(HUB_STAFF_OPEN_OPERATIONS="{}"))


def test_unconfigured_password_fails_closed(db, frontend):
    client = create_app(_config(HUB_STAFF_PASSWORD="short")).test_client()
    assert client.get("/api/campaigns", base_url=HUB).status_code == 503
    assert sign_in(client, password="short").status_code == 503


def test_disabled_gate_leaves_hub_open_and_reports_it(db, frontend):
    client = create_app(_config(HUB_STAFF_AUTH_ENABLED=False)).test_client()
    assert client.get("/api/campaigns", base_url=HUB).status_code == 200
    assert client.get("/api/auth/session", base_url=HUB).json == {"enabled": False, "email": None}
    assert sign_in(client).status_code == 404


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


def test_open_operations_never_return_payment_or_contact_fields(db, frontend):
    from flask import jsonify
    sample = [{"slug": "a", "title": "A", "budget": {"total": 5000, "paid": 100},
               "client_email": "label@example.test",
               "creators": [{"username": "c", "per_post_rate": 50, "total_rate": 150,
                             "paid": True, "payment_date": "2026-11-30",
                             "paypal_email": "c@example.test", "posts_owed": 3}]}]
    app = create_app(_config(HUB_STAFF_OPEN_OPERATIONS=json.dumps(["GET campaigns.list_campaigns"])))
    app.view_functions["campaigns.list_campaigns"] = lambda: jsonify(sample)
    client = app.test_client()
    anonymous = client.get("/api/campaigns", base_url=HUB).json
    assert anonymous == [{"slug": "a", "title": "A", "budget": {"total": 5000},
                          "creators": [{"username": "c", "posts_owed": 3}]}]
    assert client.get("/api/campaigns", base_url=HUB, headers=SERVICE).json == sample
    assert sign_in(client).status_code == 200
    assert client.get("/api/campaigns", base_url=HUB).json == sample
