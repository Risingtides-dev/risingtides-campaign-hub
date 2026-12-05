"""Network and outreach quotes: cent-precise rates, integral post counts, literal handles."""
import pytest

from campaign_manager.models import Campaign, NetworkCreator, OutreachMessage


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


# ── ManyChat delivery key guard ──────────────────────────────────────


def _send_url(slug="truth"):
    return f"/api/campaign/{slug}/outreach/send"


def _setup_send(db, slug="truth-send"):
    with db.get_session() as s:
        c = Campaign(slug=slug, title="Send", artist="A", song="S")
        s.add(c)
        s.commit()
        cid = c.id
    with db.get_session() as s:
        s.add(NetworkCreator(username="alice", manychat_subscriber_id="sub-001"))
        s.commit()
    db.add_outreach_messages(cid, [{"username": "alice", "rate": 50, "posts": 1}])
    return cid


@pytest.mark.parametrize("bad_key", [None, "", "   ", 5])
def test_bad_manychat_key_returns_503_before_drafts(db, client, bad_key, monkeypatch):
    cid = _setup_send(db)
    client.application.config["MANYCHAT_API_KEY"] = bad_key

    import requests as req_mod
    calls = []
    monkeypatch.setattr(req_mod, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_send_url("truth-send"), json={"message_template": "hi"})
    assert resp.status_code == 503
    assert resp.get_json() == {"ok": False, "error": "Outreach delivery is not configured", "sent": [], "errors": []}
    assert calls == []
    assert db.get_outreach_message(cid, "alice")["status"] == "draft"


def test_503_exact_shape(db, client):
    _setup_send(db, slug="truth-shape")
    client.application.config["MANYCHAT_API_KEY"] = None
    resp = client.post(_send_url("truth-shape"), json={})
    assert resp.status_code == 503
    body = resp.get_json()
    assert set(body.keys()) == {"ok", "error", "sent", "errors"}
    assert body["ok"] is False
    assert body["sent"] == []
    assert body["errors"] == []


def _mock_post(monkeypatch, status_code=200, json_body=None, raise_exc=None):
    import requests as req_mod

    class FakeResponse:
        def __init__(self):
            self.status_code = status_code

        def json(self):
            if json_body is None:
                raise ValueError("no json")
            return json_body

    def fake_post(*args, **kwargs):
        if raise_exc:
            raise raise_exc
        return FakeResponse()

    monkeypatch.setattr(req_mod, "post", fake_post)


def test_confirmed_200_success_moves_to_sent(db, client, monkeypatch):
    cid = _setup_send(db, slug="truth-confirmed")
    client.application.config["MANYCHAT_API_KEY"] = "valid-key-xxxxxxxxxxxxxxxxxxxxxxxx"
    _mock_post(monkeypatch, status_code=200, json_body={"status": "success"})

    resp = client.post(_send_url("truth-confirmed"), json={"message_template": "hi {creator}"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert body["sent"] == ["alice"]
    assert body["errors"] == []
    assert db.get_outreach_message(cid, "alice")["status"] == "sent"


def test_unconfirmed_200_body_moves_to_unknown(db, client, monkeypatch):
    cid = _setup_send(db, slug="truth-unconfirmed")
    client.application.config["MANYCHAT_API_KEY"] = "valid-key-xxxxxxxxxxxxxxxxxxxxxxxx"
    _mock_post(monkeypatch, status_code=200, json_body={"status": "failed"})

    resp = client.post(_send_url("truth-unconfirmed"), json={"message_template": "hi"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["sent"] == []
    assert body["errors"][0]["username"] == "alice"
    assert db.get_outreach_message(cid, "alice")["status"] == "unknown"


@pytest.mark.parametrize("rate,expected", [
    (125.75, "$125.75"),
    (125.00, "$125.00"),
    (50.00, "$50.00"),
    (0.50, "$0.50"),
])
def test_send_personalizes_rate_format(db, client, monkeypatch, rate, expected):
    slug = f"truth-rate-{int(rate * 100)}"
    cid = _setup_send(db, slug=slug)
    db.update_outreach_message(cid, "alice", {"rate_offered": rate})
    client.application.config["MANYCHAT_API_KEY"] = "valid-key-xxxxxxxxxxxxxxxxxxxxxxxx"

    captured = {}

    import requests as req_mod

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"status": "success"}

    def capture_post(url, headers=None, json=None, timeout=None):
        captured["text"] = json["data"]["content"]["messages"][0]["text"]
        return FakeResponse()

    monkeypatch.setattr(req_mod, "post", capture_post)

    client.post(_send_url(slug), json={"message_template": "${rate}"})
    assert captured["text"] == expected
