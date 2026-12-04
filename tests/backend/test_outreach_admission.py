"""Outreach send: atomic claim semantics and non-retryable outcome states."""
import pytest
import requests as requests_lib
from unittest.mock import MagicMock, patch

from campaign_manager.models import Campaign, NetworkCreator


def _make_campaign(db, slug):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Admission", artist="A", song="S")
        session.add(campaign)
        session.commit()
        return campaign.id


def _add_draft(db, campaign_id, username="alice", subscriber_id="sub_001"):
    with db.get_session() as session:
        session.add(NetworkCreator(username=username, manychat_subscriber_id=subscriber_id))
        session.commit()
    db.add_outreach_messages(campaign_id, [{"username": username, "rate": 50, "posts": 1}])


def _success_response():
    mock = MagicMock()
    mock.status_code = 200
    mock.json.return_value = {"status": "success"}
    return mock


# ── Claim committed before HTTP call ─────────────────────────────────

def test_claim_committed_before_http_call(db, app):
    """message_text and status=sending are persisted before the HTTP call fires."""
    slug = "claim-before-http"
    campaign_id = _make_campaign(db, slug)
    _add_draft(db, campaign_id)
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    observed_before_http = {}

    def mock_post(*args, **kwargs):
        # Read the message state at the moment the HTTP call would be made
        msg = db.get_outreach_message(campaign_id, "alice")
        observed_before_http["status"] = msg["status"]
        observed_before_http["message_text"] = msg["message_text"]
        return _success_response()

    with patch("campaign_manager.blueprints.outreach.requests.post", side_effect=mock_post):
        with app.test_client() as c:
            c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi {creator}"})

    assert observed_before_http["status"] == "sending"
    assert observed_before_http["message_text"] == "Hi alice"


def test_nested_send_cannot_replay_claimed_message(db, app):
    """A second concurrent send skips a row already in sending state."""
    slug = "no-replay"
    campaign_id = _make_campaign(db, slug)
    _add_draft(db, campaign_id)
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    # Manually claim the draft first
    claimed = db.claim_outreach_delivery(campaign_id, "alice", "already claimed")
    assert claimed is True

    with patch("campaign_manager.blueprints.outreach.requests.post") as mock_post:
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi {creator}"})

    # Second send must not have made any HTTP call
    mock_post.assert_not_called()
    body = resp.get_json()
    assert body["sent"] == []


# ── Unknown provider outcomes go to unknown, never retried ───────────

@pytest.mark.parametrize("failure_mode", [
    "timeout",
    "connection_error",
    "non_200",
    "non_success_body",
])
def test_unknown_provider_outcome_is_reserved_and_never_replayed(db, app, failure_mode):
    slug = f"unknown-{failure_mode}"
    campaign_id = _make_campaign(db, slug)
    _add_draft(db, campaign_id, subscriber_id=f"sub_{failure_mode}")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    if failure_mode == "timeout":
        side_effect = requests_lib.Timeout()
    elif failure_mode == "connection_error":
        side_effect = requests_lib.ConnectionError()
    elif failure_mode == "non_200":
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        side_effect = None
    elif failure_mode == "non_success_body":
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "error"}
        side_effect = None

    if failure_mode in ("timeout", "connection_error"):
        patch_target = patch("campaign_manager.blueprints.outreach.requests.post", side_effect=side_effect)
    else:
        patch_target = patch("campaign_manager.blueprints.outreach.requests.post", return_value=mock_resp)

    with patch_target:
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    body = resp.get_json()
    assert body["sent"] == []
    assert len(body["errors"]) > 0

    # Row must be in unknown state, never returned to draft
    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "unknown"

    # A second send call must not touch this unknown row
    with patch("campaign_manager.blueprints.outreach.requests.post") as mock_post2:
        with app.test_client() as c2:
            resp2 = c2.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    mock_post2.assert_not_called()
    assert resp2.get_json()["sent"] == []
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "unknown"


# ── Worker loss leaves non-retryable sending ─────────────────────────

def test_worker_loss_leaves_sending_non_retryable(db, app):
    """A row stuck in sending (no finish_outreach_delivery called) is never auto-retried."""
    slug = "worker-loss"
    campaign_id = _make_campaign(db, slug)
    _add_draft(db, campaign_id, subscriber_id="sub_wl")
    app.config["MANYCHAT_API_KEY"] = "valid-key"

    # Simulate worker loss: claim without finish
    claimed = db.claim_outreach_delivery(campaign_id, "alice", "worker died")
    assert claimed is True

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "sending"

    # A subsequent send call must not touch this row
    with patch("campaign_manager.blueprints.outreach.requests.post") as mock_post:
        with app.test_client() as c:
            resp = c.post(f"/api/campaign/{slug}/outreach/send", json={"message_template": "Hi"})

    mock_post.assert_not_called()
    assert resp.get_json()["sent"] == []
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "sending"
