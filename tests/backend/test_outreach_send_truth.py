"""Outreach send: key guard, provider success contract, and rate formatting."""
import pytest
from unittest.mock import MagicMock, patch

from campaign_manager.models import Campaign, NetworkCreator


def _make_campaign(db, slug="truth-send"):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Truth", artist="TheArtist", song="TheSong")
        session.add(campaign)
        session.commit()
        return campaign.id


def _add_draft(db, campaign_id, username="alice", rate=50.0, subscriber_id="sub_001"):
    with db.get_session() as session:
        session.add(NetworkCreator(username=username, manychat_subscriber_id=subscriber_id))
        session.commit()
    db.add_outreach_messages(campaign_id, [{"username": username, "rate": rate, "posts": 1}])


def _success_response():
    mock = MagicMock()
    mock.status_code = 200
    mock.json.return_value = {"status": "success"}
    return mock


# ── Key guard ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("key_value", [None, "", "   "])
def test_missing_or_blank_key_returns_503_and_preserves_draft(db, app, key_value):
    slug = f"no-key-{abs(hash(repr(key_value))) % 100000}"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id)

    if key_value is None:
        app.config.pop("MANYCHAT_API_KEY", None)
    else:
        app.config["MANYCHAT_API_KEY"] = key_value

    with patch("campaign_manager.blueprints.outreach.requests.post") as mock_post:
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(
                f"/api/campaign/{slug}/outreach/send",
                json={"message_template": "Hi {creator}"},
            )
        mock_post.assert_not_called()

    assert resp.status_code == 503
    body = resp.get_json()
    assert body["ok"] is False
    assert body["error"] == "Outreach delivery is not configured"
    assert body["sent"] == []
    assert body["errors"] == []
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "draft"


def test_non_string_key_returns_503_and_preserves_draft(db, app):
    slug = "non-string-key"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id)

    app.config["MANYCHAT_API_KEY"] = 12345

    with patch("campaign_manager.blueprints.outreach.requests.post") as mock_post:
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})
        mock_post.assert_not_called()

    assert resp.status_code == 503
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "draft"


# ── HTTP 200 requiring status: success ────────────────────────────────

def test_200_with_success_body_marks_sent(db, app):
    slug = "truth-200-ok"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id)
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=_success_response()):
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi {creator}"})

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert body["sent"] == ["alice"]
    assert body["errors"] == []
    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "sent"
    assert msg["sent_at"] != ""


_RECONCILE_MSG = "Delivery outcome unknown; reconcile before retry"


@pytest.mark.parametrize("mc_body", [
    {"status": "failed"},
    {"status": "error"},
    {"result": "ok"},
    {"status": None},
    [],
    "success",
    ValueError("private-provider-body"),
])
def test_200_with_non_success_body_goes_to_unknown_with_reconcile_error(db, app, mc_body, caplog):
    slug = f"truth-200-bad-{abs(hash(str(mc_body))) % 10000}"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id, subscriber_id="sub_bad")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    if isinstance(mc_body, Exception):
        mock_resp.json.side_effect = mc_body
    else:
        mock_resp.json.return_value = mc_body

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=mock_resp):
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    body = resp.get_json()
    assert body == {"ok": False, "sent": [], "errors": [
        {"username": "alice", "error": "Delivery outcome unknown; reconcile before retry"}]}
    row = db.get_outreach_message(campaign_id, "alice")
    assert row["status"] == "unknown"
    assert not row["sent_at"]
    assert "private-provider-body" not in resp.get_data(as_text=True) + caplog.text


def test_confirmed_provider_not_reported_sent_when_finish_returns_false(db, app):
    slug = "false-settle"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id)
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    from campaign_manager import db as _db
    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=_success_response()), \
         patch.object(_db, "finish_outreach_delivery", return_value=False):
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    body = resp.get_json()
    assert body["ok"] is False
    assert body["sent"] == []
    assert body["errors"] == [{"username": "alice", "error": _RECONCILE_MSG}]


# ── Rate formatting ───────────────────────────────────────────────────

@pytest.mark.parametrize("rate,expected_str", [
    (50.0,       "50.00"),
    (12.5,       "12.50"),
    (125.75,     "125.75"),
])
def test_rate_renders_with_two_decimals_in_sent_message(db, app, rate, expected_str):
    slug = f"truth-rate-{int(rate * 100)}"
    campaign_id = _make_campaign(db, slug=slug)
    _add_draft(db, campaign_id, rate=rate, subscriber_id="sub_rate")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=_success_response()):
        with app.test_client() as c:
            c.environ_base["HTTP_X_HUB_WRITE_KEY"] = "test-hub-write-key-xxxxxxxxxxxxxxxx"
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "${rate}"})

    assert resp.status_code == 200
    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["message_text"] == f"${expected_str}"
