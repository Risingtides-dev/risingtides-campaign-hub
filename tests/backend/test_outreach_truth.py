"""Network and outreach quotes: cent-precise rates, integral post counts, literal handles."""
from unittest.mock import Mock, patch

import pytest

from campaign_manager.models import Campaign, OutreachMessage


def _campaign(db, slug="truth"):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Truth", artist="Artist", song="Song")
        session.add(campaign)
        session.commit()
        return campaign.id


def _rows(db):
    with db.get_session() as session:
        return session.query(OutreachMessage).count()


@pytest.mark.parametrize("rate", [0, 0.0, 0.01, 10, 10.5, 99.99, 1234.56])
def test_cent_precise_rates_are_valid(db, client, rate):
    response = client.post("/api/network", json={"username": "alice", "default_rate": rate})
    assert response.status_code == 200
    assert db.get_network_creator("alice")["default_rate"] == rate


@pytest.mark.parametrize("rate", [10.001, 0.005, 19.999, 1.234])
def test_fractional_cent_rate_is_rejected_not_rounded(db, client, rate):
    assert client.post("/api/network", json={"username": "alice", "default_rate": rate}).status_code == 400
    assert db.get_network_creators() == []
    db.add_network_creator({"username": "bob", "default_rate": 5})
    assert client.put("/api/network/bob", json={"default_rate": rate}).status_code == 400
    assert db.get_network_creator("bob")["default_rate"] == 5


def test_zero_rate_and_integral_float_posts_are_preserved(db, client):
    assert client.post(
        "/api/network", json={"username": "alice", "default_rate": 0, "default_posts": 2.0}
    ).status_code == 200
    creator = db.get_network_creator("alice")
    assert creator["default_rate"] == 0
    assert creator["default_posts"] == 2
    assert isinstance(creator["default_posts"], int)

    _campaign(db)
    response = client.post(
        "/api/campaign/truth/outreach/add",
        json={"creators": [{"username": "bob", "rate": 0, "posts": 3.0}]},
    )
    assert response.status_code == 200
    message = db.get_outreach_messages(db.get_campaign_id("truth"))[0]
    assert message["rate_offered"] == 0
    assert message["posts_offered"] == 3


def test_outreach_batch_with_fractional_cent_rate_writes_nothing(db, client):
    _campaign(db)
    response = client.post(
        "/api/campaign/truth/outreach/add",
        json=[{"username": "ok", "rate": 10.5, "posts": 1}, {"username": "bad", "rate": 10.005}],
    )
    assert response.status_code == 400
    assert _rows(db) == 0


@pytest.mark.parametrize("payload", ['"x"', '5', 'null', '[1]', '{"creators": "x"}', '{"creators": [[]]}'])
def test_outreach_add_non_list_or_non_object_entries_are_400(db, client, payload):
    _campaign(db)
    response = client.post(
        "/api/campaign/truth/outreach/add", data=payload, content_type="application/json"
    )
    assert response.status_code == 400
    assert _rows(db) == 0


def test_literal_identity_for_read_update_remove(db):
    db.add_network_creator({"username": "a_b", "default_rate": 1})
    db.add_network_creator({"username": "axb", "default_rate": 2})
    assert db.get_network_creator("a_b")["default_rate"] == 1
    assert db.get_network_creator("@A_B")["default_rate"] == 1
    assert db.get_network_creator("%") is None
    assert db.update_network_creator("%", {"default_rate": 9}) is None
    assert db.remove_network_creator("%") is False
    assert db.remove_network_creator("a_") is False
    assert db.remove_network_creator("a_b") is True
    assert db.get_network_creator("axb")["default_rate"] == 2


def _delivery_draft(db, rate=50):
    cid = _campaign(db)
    db.add_network_creator({"username": "alice", "manychat_subscriber_id": "sub_001"})
    db.add_outreach_messages(cid, [{"username": "alice", "rate": rate, "posts": 2}])
    return cid


SEND_URL = "/api/campaign/truth/outreach/send"
SEND_PAYLOAD = {"message_template": "Hi {creator}, {artist} - {song}: ${rate} for {posts}"}


@pytest.mark.parametrize("key", [None, "", "   ", 12345])
def test_invalid_provider_key_disables_delivery(db, app, client, key):
    cid = _delivery_draft(db)
    before = db.get_outreach_message(cid, "alice")
    if key is None:
        app.config.pop("MANYCHAT_API_KEY", None)
    else:
        app.config["MANYCHAT_API_KEY"] = key
    with patch.multiple(
        db, get_outreach_messages=_forbid_draft_access(), get_outreach_message=_forbid_draft_access(),
        claim_outreach_delivery=_forbid_draft_access(), finish_outreach_delivery=_forbid_draft_access(),
        update_outreach_message=_forbid_draft_access(),
    ), patch("requests.post", side_effect=AssertionError("provider called")):
        response = client.post(SEND_URL, json=SEND_PAYLOAD)
    assert response.status_code == 503
    assert response.get_json() == {
        "ok": False, "error": "Outreach delivery is not configured", "sent": [], "errors": [],
    }
    assert db.get_outreach_message(cid, "alice") == before


def _forbid_draft_access():
    return Mock(side_effect=AssertionError("draft accessed"))


@pytest.mark.parametrize("body", [
    {"status": "success"}, {"status": "error", "message": "private-provider-body"},
    {}, {"status": None}, [], "success", None, ValueError("private-provider-body"),
])
def test_http_200_requires_confirmed_success(db, app, client, body, caplog):
    cid = _delivery_draft(db)
    app.config["MANYCHAT_API_KEY"] = "test-key"
    provider = Mock(status_code=200)
    if isinstance(body, Exception):
        provider.json.side_effect = body
    else:
        provider.json.return_value = body
    with patch("requests.post", return_value=provider) as post:
        response = client.post(SEND_URL, json=SEND_PAYLOAD)
    post.assert_called_once()
    assert response.status_code == 200
    confirmed = body == {"status": "success"}
    row = db.get_outreach_message(cid, "alice")
    assert row["status"] == ("sent" if confirmed else "unknown")
    assert bool(row["sent_at"]) == confirmed
    assert response.get_json()["ok"] == confirmed
    assert response.get_json()["sent"] == (["alice"] if confirmed else [])
    if confirmed:
        assert response.get_json()["errors"] == []
    else:
        assert "reconcile before retry" in response.get_json()["errors"][0]["error"]
    assert "private-provider-body" not in response.get_data(as_text=True) + caplog.text


@pytest.mark.parametrize("rate,formatted", [(125.75, "125.75"), (125, "125.00"), (50, "50.00"), (0.5, "0.50")])
def test_delivery_formats_total_rate(db, app, client, rate, formatted):
    cid = _delivery_draft(db, rate)
    app.config["MANYCHAT_API_KEY"] = "test-key"
    provider = Mock(status_code=200)
    provider.json.return_value = {"status": "success"}
    with patch("requests.post", return_value=provider) as post:
        response = client.post(SEND_URL, json=SEND_PAYLOAD)
    assert response.get_json()["sent"] == ["alice"]
    expected = f"Hi alice, Artist - Song: ${formatted} for 2"
    assert db.get_outreach_message(cid, "alice")["message_text"] == expected
    assert post.call_args.kwargs["json"]["data"]["content"]["messages"] == [{"type": "text", "text": expected}]
