"""Network and outreach quotes: cent-precise rates, integral post counts, literal handles."""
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
