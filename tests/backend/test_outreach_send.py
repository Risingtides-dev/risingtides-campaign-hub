"""Outreach drafts are marked sent without any outbound request."""
import requests

try:  # httpx is not a project dependency; patch it only when installed.
    import httpx
except ImportError:  # pragma: no cover - depends on environment
    httpx = None

from campaign_manager.models import Campaign, NetworkCreator


def _make_campaign(db, slug="outreach-send"):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Outreach send", artist="Artist", song="Song")
        session.add(campaign)
        session.commit()
        return campaign.id


def _add_draft(db, campaign_id, username="alice"):
    with db.get_session() as session:
        session.add(NetworkCreator(username=username))
        session.commit()
    db.add_outreach_messages(campaign_id, [{"username": username, "rate": 50, "posts": 1}])


def _forbid_http(monkeypatch):
    calls = []

    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("outbound HTTP request is not allowed")

    monkeypatch.setattr(requests, "post", fail)
    monkeypatch.setattr(requests, "request", fail)
    monkeypatch.setattr(requests.Session, "request", fail)
    if httpx is not None:
        monkeypatch.setattr(httpx, "post", fail)
        monkeypatch.setattr(httpx, "request", fail)
        monkeypatch.setattr(httpx.Client, "request", fail)
    return calls


def test_mark_sent_records_message_and_makes_no_http_request(db, client, monkeypatch):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    calls = _forbid_http(monkeypatch)

    response = client.post(
        "/api/campaign/outreach-send/outreach/mark-sent",
        json={
            "usernames": ["alice"],
            "message_template": "Hey {creator}, {artist} - {song}: ${rate} for {posts} post(s)",
        },
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body == {"ok": True, "sent": ["alice"], "errors": []}
    assert calls == []

    message = db.get_outreach_message(campaign_id, "alice")
    assert message["status"] == "sent"
    assert message["message_text"] == "Hey alice, Artist - Song: $50.00 for 1 post(s)"
    assert message["sent_at"] != ""


def test_mark_sent_personalizes_offered_total_to_cents(db, client, monkeypatch):
    campaign_id = _make_campaign(db, slug="outreach-cents")
    _add_draft(db, campaign_id)
    db.update_outreach_message(campaign_id, "alice", {"rate_offered": 125.75})
    calls = _forbid_http(monkeypatch)

    response = client.post(
        "/api/campaign/outreach-cents/outreach/mark-sent",
        json={"usernames": ["alice"], "message_template": "${rate}"},
    )

    assert response.status_code == 200
    message = db.get_outreach_message(campaign_id, "alice")
    assert message["message_text"] == "$125.75"
    assert message["rate_offered"] == 125.75
    assert calls == []


def test_mark_sent_personalizes_whole_dollar_total_with_cents(db, client, monkeypatch):
    campaign_id = _make_campaign(db, slug="outreach-whole-dollar")
    _add_draft(db, campaign_id)
    db.update_outreach_message(campaign_id, "alice", {"rate_offered": 125.00})
    calls = _forbid_http(monkeypatch)

    response = client.post(
        "/api/campaign/outreach-whole-dollar/outreach/mark-sent",
        json={"usernames": ["alice"], "message_template": "${rate}"},
    )

    assert response.status_code == 200
    message = db.get_outreach_message(campaign_id, "alice")
    assert message["message_text"] == "$125.00"
    assert message["rate_offered"] == 125.00
    assert calls == []


def test_mark_sent_only_touches_selected_drafts(db, client, monkeypatch):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id, "alice")
    _add_draft(db, campaign_id, "bob")
    calls = _forbid_http(monkeypatch)

    response = client.post(
        "/api/campaign/outreach-send/outreach/mark-sent",
        json={"usernames": ["@alice"], "message_template": "Hi {creator}"},
    )
    assert response.status_code == 200
    assert response.get_json()["sent"] == ["alice"]
    assert calls == []
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "sent"
    assert db.get_outreach_message(campaign_id, "bob")["status"] == "draft"


def test_mark_sent_rejects_non_drafts_and_unknown_users(db, client):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    payload = {"usernames": ["alice"], "message_template": "Hi {creator}"}
    url = "/api/campaign/outreach-send/outreach/mark-sent"
    assert client.post(url, json=payload).status_code == 200

    again = client.post(url, json=payload)
    assert again.status_code == 400
    assert again.get_json()["sent"] == []
    assert "Not a draft" in again.get_json()["errors"][0]["error"]

    unknown = client.post(url, json={"usernames": ["ghost"]})
    assert unknown.status_code == 400
    assert unknown.get_json()["errors"][0]["username"] == "ghost"


def test_mark_sent_reports_no_drafts(db, client):
    _make_campaign(db, slug="no-drafts")

    response = client.post(
        "/api/campaign/no-drafts/outreach/mark-sent",
        json={"usernames": ["alice"], "message_template": "Hey {creator}"},
    )
    assert response.status_code == 400
    assert response.get_json() == {
        "ok": False,
        "error": "No draft messages to mark as sent",
        "sent": [],
        "errors": [{"username": "alice", "error": "No outreach message"}],
    }


def test_mark_sent_requires_usernames(db, client):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    url = "/api/campaign/outreach-send/outreach/mark-sent"
    assert client.post(url, json={}).status_code == 400
    assert client.post(url, json={"usernames": []}).status_code == 400
    assert client.post(url, json={"usernames": [" "]}).status_code == 400
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "draft"
    assert client.post("/api/campaign/missing/outreach/mark-sent", json={"usernames": ["a"]}).status_code == 404


def test_send_and_webhook_routes_are_gone(db, client):
    campaign_id = _make_campaign(db)
    _add_draft(db, campaign_id)
    response = client.post(
        "/api/campaign/outreach-send/outreach/send",
        json={"usernames": ["alice"], "message_template": "Hi {creator}"},
    )
    assert response.status_code in (404, 405)
    assert client.post("/api/manychat/webhook", json={"subscriber_id": "x"}).status_code in (404, 405)
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "draft"
