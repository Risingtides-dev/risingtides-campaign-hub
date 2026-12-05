"""A committed outreach reservation admits at most one provider attempt."""
from unittest.mock import Mock, patch

import pytest
import requests

from tests.backend.test_outreach_truth import _delivery_draft, SEND_URL, SEND_PAYLOAD


@pytest.fixture
def delivery(db, app):
    app.config["MANYCHAT_API_KEY"] = "test-key"
    return _delivery_draft(db)


def test_claim_committed_before_provider_and_stale_snapshot_loses(db, client, delivery):
    snapshot = db.get_outreach_messages(delivery)
    expected = "Hi alice, Artist - Song: $50.00 for 2"
    provider = Mock(status_code=200)
    provider.json.return_value = {"status": "success"}

    def send_content(url, **kwargs):
        row = db.get_outreach_message(delivery, "alice")
        assert row["status"] == "sending"
        assert row["message_text"] == expected
        assert not row["sent_at"]
        assert url == "https://api.manychat.com/fb/sending/sendContent"
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert kwargs["json"]["subscriber_id"] == "sub_001"
        assert kwargs["json"]["data"]["content"]["messages"][0]["text"] == expected
        assert kwargs["allow_redirects"] is False
        return provider

    with patch("requests.post", side_effect=send_content) as post:
        assert client.post(SEND_URL, json=SEND_PAYLOAD).get_json()["sent"] == ["alice"]
        # Simulate another worker that read the draft before the first commit.
        with patch.object(db, "get_outreach_messages", return_value=snapshot):
            assert client.post(SEND_URL, json=SEND_PAYLOAD).get_json()["sent"] == []
        post.assert_called_once()
    row = db.get_outreach_message(delivery, "alice")
    assert row["status"] == "sent"
    assert row["message_text"] == expected
    assert row["sent_at"]


@pytest.mark.parametrize("failure,error", [
    (requests.Timeout("private-provider-detail"), "Delivery outcome unknown; reconcile before retry"),
    (requests.ConnectionError("private-provider-detail"), "Delivery outcome unknown; reconcile before retry"),
    (503, "ManyChat API error: 503"),
    (200, "Delivery outcome unknown; reconcile before retry"),
])
def test_unknown_delivery_is_never_replayed(db, client, delivery, failure, error, caplog):
    provider = Mock(status_code=failure)
    provider.json.return_value = {"status": "error", "message": "private-provider-detail"}
    with patch("requests.post", return_value=provider,
               side_effect=failure if isinstance(failure, Exception) else None) as post:
        first = client.post(SEND_URL, json=SEND_PAYLOAD)
        assert first.get_json() == {
            "ok": False, "sent": [], "errors": [{"username": "alice", "error": error}],
        }
        row = db.get_outreach_message(delivery, "alice")
        assert row["status"] == "unknown"
        assert not row["sent_at"]
        assert client.post(SEND_URL, json={"message_template": "different"}).get_json()["sent"] == []
        post.assert_called_once()
    assert db.get_outreach_message(delivery, "alice") == row
    assert "private-provider-detail" not in first.get_data(as_text=True) + caplog.text


def test_worker_loss_leaves_sending_reserved(db, client, delivery):
    with patch("requests.post", side_effect=SystemExit("worker lost")) as post:
        with pytest.raises(SystemExit):
            client.post(SEND_URL, json=SEND_PAYLOAD)
        row = db.get_outreach_message(delivery, "alice")
        assert row["status"] == "sending"
        assert row["message_text"] == "Hi alice, Artist - Song: $50.00 for 2"
        assert not row["sent_at"]
        assert client.post(SEND_URL, json=SEND_PAYLOAD).get_json()["sent"] == []
        post.assert_called_once()
    assert db.get_outreach_message(delivery, "alice") == row


@pytest.mark.parametrize("subscriber_id", [None, "", "   "])
def test_missing_subscriber_does_not_claim(db, client, delivery, subscriber_id):
    if subscriber_id is None:
        assert db.remove_network_creator("alice")
    else:
        db.update_network_creator("alice", {"manychat_subscriber_id": subscriber_id})
    before = db.get_outreach_message(delivery, "alice")
    with patch("requests.post") as post:
        assert client.post(SEND_URL, json=SEND_PAYLOAD).get_json() == {
            "ok": False, "sent": [], "errors": [{"username": "alice", "error": "No ManyChat subscriber ID"}],
        }
        post.assert_not_called()
    assert db.get_outreach_message(delivery, "alice") == before


def test_mixed_batch_sends_only_eligible_drafts(db, client, delivery):
    db.add_network_creator({"username": "bob", "manychat_subscriber_id": "  "})
    db.add_outreach_messages(delivery, [{"username": "bob", "rate": 10, "posts": 1},
                                        {"username": "carol", "rate": 10, "posts": 1}])
    provider = Mock(status_code=200)
    provider.json.return_value = {"status": "success"}
    with patch("requests.post", return_value=provider) as post:
        body = client.post(SEND_URL, json=SEND_PAYLOAD).get_json()
    post.assert_called_once()
    assert post.call_args.kwargs["json"]["subscriber_id"] == "sub_001"
    assert body["ok"] is True and body["sent"] == ["alice"]
    assert sorted(e["username"] for e in body["errors"]) == ["bob", "carol"]
    assert {e["error"] for e in body["errors"]} == {"No ManyChat subscriber ID"}
    for name in ("bob", "carol"):
        row = db.get_outreach_message(delivery, name)
        assert row["status"] == "draft" and not row["message_text"] and not row["sent_at"]


@pytest.mark.parametrize("status", ["sending", "unknown", "sent"])
def test_reserved_rows_are_never_posted(db, client, delivery, status):
    db.update_outreach_message(delivery, "alice", {"status": status, "message_text": "kept"})
    before = db.get_outreach_message(delivery, "alice")
    snapshot = [dict(before, status="draft")]
    with patch("requests.post") as post, patch.object(db, "get_outreach_messages", return_value=snapshot):
        for _ in range(2):
            assert client.post(SEND_URL, json=SEND_PAYLOAD).get_json()["sent"] == []
        post.assert_not_called()
    assert db.get_outreach_message(delivery, "alice") == before


def test_false_settlement_is_not_reported_sent(db, client, delivery):
    provider = Mock(status_code=200)
    provider.json.return_value = {"status": "success"}
    with patch("requests.post", return_value=provider) as post, \
            patch.object(db, "finish_outreach_delivery", return_value=False) as finish:
        body = client.post(SEND_URL, json=SEND_PAYLOAD).get_json()
    post.assert_called_once()
    finish.assert_called_once_with(delivery, "alice", True)
    assert body == {"ok": False, "sent": [], "errors": [
        {"username": "alice", "error": "Delivery outcome unknown; reconcile before retry"}]}
    row = db.get_outreach_message(delivery, "alice")
    assert row["status"] == "sending" and not row["sent_at"]


def test_mixed_batch_eligible_and_ineligible(db, client, delivery):
    """One creator with a valid subscriber is sent; one without is skipped."""
    from campaign_manager.models import NetworkCreator
    with db.get_session() as session:
        session.add(NetworkCreator(username="bob"))
        session.commit()
    db.add_outreach_messages(delivery, [{"username": "bob", "rate": 50, "posts": 1}])

    provider = Mock(status_code=200)
    provider.json.return_value = {"status": "success"}
    with patch("requests.post", return_value=provider) as post:
        resp = client.post(SEND_URL, json=SEND_PAYLOAD)
    body = resp.get_json()
    assert body["sent"] == ["alice"]
    assert body["errors"] == [{"username": "bob", "error": "No ManyChat subscriber ID"}]
    assert body["ok"] is True
    post.assert_called_once()
    assert db.get_outreach_message(delivery, "alice")["status"] == "sent"
    assert db.get_outreach_message(delivery, "bob")["status"] == "draft"


def test_send_requires_write_key(db, anon_client, delivery):
    with patch("requests.post") as post:
        assert anon_client.post(SEND_URL, json=SEND_PAYLOAD).status_code == 401
        post.assert_not_called()
    assert db.get_outreach_message(delivery, "alice")["status"] == "draft"


@pytest.mark.parametrize("body", [
    {"json": {}}, {"json": {"message_template": "  "}}, {"json": {"message_template": 5}},
    {"json": ["x"]}, {"data": "not json", "content_type": "application/json"},
])
def test_invalid_template_rejected_before_claim(db, client, delivery, body):
    with patch("requests.post") as post, patch.object(db, "get_outreach_messages") as read:
        response = client.post(SEND_URL, **body)
        assert response.status_code == 400
        assert response.get_json() == {
            "ok": False, "error": "message_template is required", "sent": [], "errors": [],
        }
        post.assert_not_called()
        read.assert_not_called()
    assert db.get_outreach_message(delivery, "alice")["status"] == "draft"
