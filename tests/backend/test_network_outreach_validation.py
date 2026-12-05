"""Network roster and outreach drafts reject invalid rates, posts and handles."""
import pytest

from campaign_manager.models import Campaign, OutreachMessage


def _campaign(db, slug="validation"):
    with db.get_session() as session:
        campaign = Campaign(slug=slug, title="Validation", artist="Artist", song="Song")
        session.add(campaign)
        session.commit()
        return campaign.id


def _outreach_rows(db):
    with db.get_session() as session:
        return session.query(OutreachMessage).count()


BAD_RATES = [-1, -0.01, True, False, "10", "abc", None, [], {}, float("inf"), float("nan"), 1e999, 10.005, 0.001]
BAD_POSTS = [0, -1, 1.5, 2147483648, 2.5, True, False, "2", "x", None, [], {}, float("inf"), float("nan")]
BAD_HANDLES = ["", "   ", "@", " @ ", None, 5, [], {}, True, "a" * 256]


@pytest.mark.parametrize("rate", BAD_RATES)
def test_network_create_rejects_bad_rate(db, client, rate):
    response = client.post("/api/network", json={"username": "alice", "default_rate": rate})
    assert response.status_code == 400
    assert db.get_network_creators() == []


@pytest.mark.parametrize("posts", BAD_POSTS)
def test_network_create_rejects_bad_posts(db, client, posts):
    response = client.post("/api/network", json={"username": "alice", "default_posts": posts})
    assert response.status_code == 400
    assert db.get_network_creators() == []


@pytest.mark.parametrize("handle", BAD_HANDLES)
def test_network_create_rejects_bad_handle(db, client, handle):
    response = client.post("/api/network", json={"username": handle})
    assert response.status_code == 400
    assert db.get_network_creators() == []


@pytest.mark.parametrize("body", ['[]', '"alice"', '5', 'null', '{bad'])
def test_network_create_rejects_non_object_bodies(db, client, body):
    response = client.post("/api/network", data=body, content_type="application/json")
    assert response.status_code == 400
    assert response.get_json()["error"]
    assert db.get_network_creators() == []


def test_network_create_rejects_bad_niches(db, client):
    response = client.post("/api/network", json={"username": "alice", "niches": "music"})
    assert response.status_code == 400
    assert db.get_network_creators() == []


def test_network_create_accepts_zero_price_and_ordinary_quote(db, client):
    free = client.post("/api/network", json={"username": "@Free", "default_rate": 0, "default_posts": 1})
    paid = client.post("/api/network", json={"username": "paid", "default_rate": 125.5, "default_posts": 3})
    assert free.status_code == 200
    assert paid.status_code == 200
    assert db.get_network_creator("free")["default_rate"] == 0
    assert db.get_network_creator("paid")["default_rate"] == 125.5
    assert db.get_network_creator("paid")["default_posts"] == 3


def test_network_create_defaults_when_omitted(db, client):
    assert client.post("/api/network", json={"username": "alice"}).status_code == 200
    creator = db.get_network_creator("alice")
    assert creator["default_rate"] == 0
    assert creator["default_posts"] == 1


@pytest.mark.parametrize("field,value", [
    ("default_rate", -5),
    ("default_rate", float("nan")),
    ("default_rate", True),
    ("default_posts", 0),
    ("default_posts", 1.5),
    ("default_posts", "2"),
    ("username", "@"),
    ("notes", 5),
])
def test_network_update_rejects_invalid_and_changes_nothing(db, client, field, value):
    db.add_network_creator({"username": "alice", "default_rate": 100, "default_posts": 2})
    before = db.get_network_creator("alice")
    response = client.put("/api/network/alice", json={"notes": "changed", field: value})
    assert response.status_code == 400
    assert db.get_network_creator("alice") == before


def test_network_update_accepts_valid_and_ignores_unknown_fields(db, client):
    db.add_network_creator({"username": "alice", "default_rate": 100})
    response = client.put(
        "/api/network/alice",
        json={"default_rate": 0, "default_posts": 4, "id": 99, "to_dict": "x"},
    )
    assert response.status_code == 200
    creator = db.get_network_creator("alice")
    assert creator["default_rate"] == 0
    assert creator["default_posts"] == 4


def test_network_update_rejects_non_object(db, client):
    db.add_network_creator({"username": "alice"})
    response = client.put("/api/network/alice", json=[1])
    assert response.status_code == 400


@pytest.mark.parametrize("rate", BAD_RATES)
def test_outreach_add_rejects_bad_rate(db, client, rate):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add",
        json=[{"username": "alice", "rate": rate, "posts": 1}],
    )
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


@pytest.mark.parametrize("posts", BAD_POSTS)
def test_outreach_add_rejects_bad_posts(db, client, posts):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add",
        json=[{"username": "alice", "rate": 10, "posts": posts}],
    )
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


@pytest.mark.parametrize("handle", BAD_HANDLES)
def test_outreach_add_rejects_bad_handle(db, client, handle):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add",
        json=[{"username": handle, "rate": 10, "posts": 1}],
    )
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


@pytest.mark.parametrize("payload", [
    {"creators": "alice"},
    {"creators": {"username": "alice"}},
    {},
    "alice",
    5,
    None,
    [None],
    ["alice"],
    [[]],
])
def test_outreach_add_rejects_bad_shapes(db, client, payload):
    _campaign(db)
    response = client.post("/api/campaign/validation/outreach/add", json=payload)
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


def test_outreach_add_rejects_malformed_json(db, client):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add", data="{bad", content_type="application/json"
    )
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


def test_outreach_add_is_atomic_when_a_later_entry_is_invalid(db, client):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add",
        json=[
            {"username": "alice", "rate": 10, "posts": 1},
            {"username": "bob", "rate": -1, "posts": 1},
        ],
    )
    assert response.status_code == 400
    assert _outreach_rows(db) == 0


def test_outreach_add_accepts_zero_price_and_ordinary_quote(db, client):
    _campaign(db)
    response = client.post(
        "/api/campaign/validation/outreach/add",
        json={"creators": [
            {"username": "@Free", "rate": 0, "posts": 1},
            {"username": "paid", "rate": 250.5, "posts": 3, "platform": "Instagram"},
            {"username": "defaults"},
        ]},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["added"] == 3
    by_name = {m["username"]: m for m in body["messages"]}
    assert by_name["free"]["rate_offered"] == 0
    assert by_name["paid"]["rate_offered"] == 250.5
    assert by_name["paid"]["posts_offered"] == 3
    assert by_name["paid"]["platform"] == "instagram"
    assert by_name["defaults"]["posts_offered"] == 1
    assert by_name["defaults"]["platform"] == "tiktok"
