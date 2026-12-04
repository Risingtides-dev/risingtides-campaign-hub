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
def test_missing_or_blank_key_returns_503_and_preserves_draft(db, client, app, key_value):
    campaign_id = _make_campaign(db, slug=f"no-key-{repr(key_value)[:6]}")
    _add_draft(db, campaign_id)

    with app.test_request_context():
        if key_value is None:
            app.config.pop("MANYCHAT_API_KEY", None)
        else:
            app.config["MANYCHAT_API_KEY"] = key_value

    with app.test_client() as c:
        resp = c.post(
            f"/api/campaign/no-key-{repr(key_value)[:6]}/outreach/send",
            json={"message_template": "Hi {creator}"},
        )

    assert resp.status_code == 503
    body = resp.get_json()
    assert body["ok"] is False
    assert body["error"] == "Outreach delivery is not configured"
    assert body["sent"] == []
    # Draft must not have been touched
    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "draft"
    assert msg["message_text"] == ""


def test_non_string_key_returns_503_and_preserves_draft(db, app):
    slug = "non-string-key"
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="X", artist="A", song="S")
        session.add(campaign)
        session.commit()
        campaign_id = campaign.id
    _add_draft(db, campaign_id)

    app.config["MANYCHAT_API_KEY"] = 12345  # integer, not a string

    with app.test_client() as c:
        resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    assert resp.status_code == 503
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "draft"


# ── HTTP 200 requiring status: success ────────────────────────────────

def test_200_with_success_body_marks_sent(db, app):
    slug = "truth-200-ok"
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="X", artist="A", song="S")
        session.add(campaign)
        session.commit()
        campaign_id = campaign.id
    _add_draft(db, campaign_id)
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=_success_response()):
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi {creator}"})

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["sent"] == ["alice"]
    assert body["errors"] == []
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "sent"


@pytest.mark.parametrize("mc_body", [
    {"status": "failed"},
    {"status": "error"},
    {"result": "ok"},   # missing status key
    {"status": None},
    [],                 # not a dict
    "success",          # string, not dict
])
def test_200_with_non_success_body_goes_to_unknown(db, app, mc_body):
    slug = f"truth-200-bad-{abs(hash(str(mc_body))) % 10000}"
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="X", artist="A", song="S")
        session.add(campaign)
        session.commit()
        campaign_id = campaign.id
    _add_draft(db, campaign_id, subscriber_id="sub_bad")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mc_body

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=mock_resp):
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    body = resp.get_json()
    assert body["sent"] == []
    assert any("reconcile" in e["error"] for e in body["errors"])
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "unknown"


# ── Rate formatting ───────────────────────────────────────────────────

@pytest.mark.parametrize("rate,expected_str", [
    (125.75, "125.75"),
    (125.00, "125.00"),
    (50.0,   "50.00"),
    (0.5,    "0.50"),
])
def test_offered_cents_preserved_in_rendered_message(db, app, rate, expected_str):
    slug = f"truth-rate-{int(rate * 100)}"
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="X", artist="A", song="S")
        session.add(campaign)
        session.commit()
        campaign_id = campaign.id
    _add_draft(db, campaign_id, rate=rate, subscriber_id="sub_rate")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    with patch("campaign_manager.blueprints.outreach.requests.post", return_value=_success_response()):
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "${rate}"})

    assert resp.status_code == 200
    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["message_text"] == f"${expected_str}"
