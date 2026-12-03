"""Outreach send only transitions drafts to ``sent`` on confirmed ManyChat success."""
from campaign_manager import db
from campaign_manager.blueprints import outreach
from campaign_manager.models import Campaign, NetworkCreator


def _make_campaign(db, slug="outreach-send"):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Outreach send", artist="Artist", song="Song")
        session.add(campaign)
        session.commit()
        return campaign.id


def _add_draft(db, campaign_id, username="alice"):
    with db.get_session() as session:
        session.add(NetworkCreator(username=username, manychat_subscriber_id="sub-123"))
        session.commit()
    db.add_outreach_messages(campaign_id, [{"username": username, "rate": 50, "posts": 1}])


class _FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.text = ""

    def json(self):
        return {"data": {}}


def test_send_outreach_without_key_preserves_drafts(db, client, monkeypatch):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)

    calls = []
    monkeypatch.setattr(
        outreach.http_requests, "post",
        lambda *a, **kw: calls.append(a) or _FakeResponse(),
    )

    response = client.post(
        "/api/campaign/outreach-send/outreach/send",
        json={"message_template": "Hey {creator}, rate ${rate}"},
    )
    assert response.status_code == 503
    body = response.get_json()
    assert body["ok"] is False
    assert body["sent"] == []
    assert body["errors"] == []
    assert "not configured" in body["error"]
    assert calls == []

    message = db.get_outreach_message(campaign_id, "alice")
    assert message["status"] == "draft"
    assert message["sent_at"] == ""


def test_send_outreach_with_blank_key_preserves_drafts(db, client, monkeypatch):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    client.application.config["MANYCHAT_API_KEY"] = "   "

    calls = []
    monkeypatch.setattr(
        outreach.http_requests, "post",
        lambda *a, **kw: calls.append(a) or _FakeResponse(),
    )

    response = client.post(
        "/api/campaign/outreach-send/outreach/send",
        json={"message_template": "Hey {creator}"},
    )
    assert response.status_code == 503
    body = response.get_json()
    assert body["sent"] == []
    assert calls == []

    message = db.get_outreach_message(campaign_id, "alice")
    assert message["status"] == "draft"


def test_send_outreach_success_marks_sent(db, client, monkeypatch):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    client.application.config["MANYCHAT_API_KEY"] = "test-key"

    captured = []

    def fake_post(*args, **kwargs):
        captured.append((args, kwargs))
        return _FakeResponse()

    monkeypatch.setattr(outreach.http_requests, "post", fake_post)

    response = client.post(
        "/api/campaign/outreach-send/outreach/send",
        json={"message_template": "Hey {creator}, rate ${rate} for {posts} post(s)"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["sent"] == ["alice"]
    assert body["errors"] == []

    assert len(captured) == 1
    args, kwargs = captured[0]
    assert args[0] == "https://api.manychat.com/fb/sending/sendContent"
    assert kwargs["headers"]["Authorization"] == "Bearer test-key"

    message = db.get_outreach_message(campaign_id, "alice")
    assert message["status"] == "sent"
    assert message["message_text"] == "Hey alice, rate $50 for 1 post(s)"
    assert message["sent_at"] != ""
