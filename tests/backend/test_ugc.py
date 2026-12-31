"""The shared Portal is the authenticated caller. Campaign Hub owns the booking."""
import hashlib

import pytest

from campaign_manager import create_app
from campaign_manager.models import Campaign, Creator, UGCOffer

KEY = "test-portal-" + "a" * 32
HEADERS = {"X-Portal-Key": KEY}
ADMIN = "/api/campaign/song/ugc-offer"
BASE = "/api/portal/ugc/"
OWNER = {"creator_id": "creator-a", "username": "maya", "platform": "tiktok"}
BOOKING = {"username": "@Maya", "platform": "tiktok"}
CONFIG = {"PORTAL_UGC_KEY": KEY, "CREATOR_PORTAL_PUBLIC_BASE_URL": "https://creators.example"}


@pytest.fixture(autouse=True)
def seeded(app, db):
    app.config.update(CONFIG)
    with db.get_session() as session, session.begin():
        campaign = Campaign(title="Back home", slug="song", creator_brief="Show your city",
                            official_sound="1234", insta_sound="https://instagram.com/audio/321",
                            budget=17000, cobrand_link="https://internal.invalid/share/secret")
        session.add(campaign)
        session.flush()
        for platform in ("tiktok", "instagram"):
            session.add(Creator(campaign_id=campaign.id, username="Maya", platform=platform,
                                posts_owed=3, total_rate=149.99, notes="private",
                                paypal_email="test@example.org"))


def staff(client, action="issue", **values):
    return client.post(ADMIN, json={**BOOKING, "action": action, **values})


def service(client, path, **values):
    return client.post(BASE + path, headers=HEADERS, json=values)


def issue(client, **values):
    response = staff(client, **values)
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    url = response.json["url"]
    assert url.startswith("https://creators.example/#/ugc/")
    return {**OWNER, "token": url.split("/")[-1], "revision": response.json["offer"]["revision"]}


def test_booking_scope_acceptance_and_scraped_progress(client, db):
    args = issue(client, assets=["https://example.org/pack"])
    preview = service(client, "lookup", token=args["token"])
    assert preview.status_code == 200
    assert preview.json == {
        "booking_id": preview.json["booking_id"], "revision": args["revision"], "title": "Back home",
        "platform": "tiktok", "username": "maya", "posts_owed": 3, "posts_done": 0, "amount_cents": 14999,
        "sounds": ["https://www.tiktok.com/music/-1234"], "brief": "Show your city",
        "assets": ["https://example.org/pack"], "accepted": False, "paid": False,
    }
    with db.get_session() as s:
        assert s.query(UGCOffer).one().token_digest == hashlib.sha256(args["token"].encode()).hexdigest()
    assert staff(client, "status", platform="instagram").json == {"state": "none"}
    assert staff(client, "status").json["state"] == "pending"
    for wrong, code in [({"username":"other"},403), ({"platform":"instagram"},403), ({"revision":"v0"},409)]:
        assert service(client, "accept", **{**args, **wrong}).status_code == code
    assert service(client, "history", creator_id="creator-a").json == {"offers":[]}
    accepted = service(client, "accept", **args)
    assert accepted.json == {**preview.json, "accepted": True}
    assert service(client, "accept", **args).json == accepted.json
    assert service(client, "accept", **{**args, "creator_id":"other"}).status_code == 403
    assert service(client, "history", creator_id="other").json == {"offers":[]}
    assert staff(client, "status").json["state"] == "accepted"
    assert staff(client, "revoke").status_code == staff(client).status_code == 409
    with db.get_session() as s:
        rows = [r.to_dict() for r in s.query(Creator).all()]
        assert all(r["paid"] == "no" for r in rows)
    for row in rows:
        if row["platform"] == "tiktok":
            row.update(posts_done=2, paid="yes")
    db.save_creators("song", rows)
    assert service(client, "history", creator_id="creator-a").json == {
        "offers":[{**accepted.json,"paid":True,"posts_done":2}]}
    assert service(client, "lookup", token=args["token"]).status_code == 404
    assert service(client, "lookup", token=args["token"], creator_id="other").status_code == 404
    own = service(client, "lookup", token=args["token"], creator_id="creator-a")
    assert own.status_code == 200 and own.json["accepted"] and not own.json["paid"]


def test_rotation_revocation_expiry(client, db):
    old = issue(client)
    assert staff(client).status_code == 409
    new = issue(client, revision=old["revision"])
    assert service(client, "lookup", token=old["token"]).status_code == 404
    assert service(client, "accept", **old).status_code == 404
    assert staff(client, "revoke", revision=old["revision"]).status_code == 409
    assert staff(client, "revoke", revision=new["revision"]).json["state"] == "revoked"
    assert service(client, "accept", **new).status_code == 404
    last = issue(client, revision=new["revision"])
    with db.get_session() as s, s.begin():
        s.query(UGCOffer).one().expires_at = 1
    assert service(client, "accept", **last).status_code == 404
    assert staff(client, "status").json["state"] == "expired"


@pytest.mark.parametrize("field,value", [("total_rate", 99), ("posts_owed", 4), ("status","removed"),
                                        ("paid","yes"), ("added_date","2026-12-31"),
                                        ("creator_brief","Different"), ("completion_status","completed")])
def test_stale_revision_never_binds(client, db, field, value):
    args = issue(client)
    with db.get_session() as s, s.begin():
        record = (s.query(Creator).filter_by(platform="tiktok") if hasattr(Creator, field)
                  else s.query(Campaign)).one()
        setattr(record, field, value)
    assert service(client, "accept", **args).status_code == 409
    assert service(client, "history", creator_id="creator-a").json == {"offers":[]}


def test_invalid_or_ambiguous_booking(client, db):
    assert staff(client, expected_cents=1200).status_code == 409
    assert staff(client, assets=["javascript:void(0)"]).status_code == 400
    with db.get_session() as s, s.begin():
        s.query(Creator).filter_by(platform="tiktok").one().total_rate = 3.331
    assert staff(client).status_code == 409
    with db.get_session() as s, s.begin():
        s.add(Creator(username="@maya", campaign_id=s.query(Campaign).one().id,
                      platform="tiktok", posts_owed=2, total_rate=30))
    assert staff(client).status_code == 409


def test_separate_credentials(app, anon_client, client):
    assert staff(anon_client).status_code == 401
    for path in ("lookup", "accept", "history"):
        assert client.post(BASE + path, json={}).status_code == 401
        assert anon_client.post(BASE + path, headers={"X-Portal-Key":"wrong"}, json={}).status_code == 401
    app.config["PORTAL_UGC_KEY"] = "short"
    assert service(client, "history", creator_id="test").status_code == 503
    assert staff(client).status_code == 503


def test_staff_session_and_portal_separation(db):
    app = create_app({**CONFIG,"TESTING":True,"DATABASE_URL":"","SCHEDULER_ENABLED":False,
                      "HUB_STAFF_AUTH_ENABLED":True,"HUB_STAFF_PASSWORD":"stafftest123",
                      "SECRET_KEY":"b" * 40})
    client = app.test_client()
    assert service(client, "history", creator_id="creator-a").json == {"offers":[]}
    assert staff(client).status_code == 401
    origin = {"Origin":"https://localhost"}
    login = client.post("/api/auth/login", headers=origin, json={
        "email":"test@risingtidesent.com","password":"stafftest123"})
    assert login.status_code == 200
    assert client.post(ADMIN, json={**BOOKING,"action":"issue"},
                       headers={"Origin":"https://other.example"}).status_code == 403
    assert client.post(ADMIN, json={**BOOKING,"action":"issue"}, headers=origin).status_code == 200
    assert client.post(BASE+"history", json={"creator_id":"creator-a"}, headers=origin).status_code == 401


def test_postgres_first_acceptance_wins(app, client, db, monkeypatch):
    import os
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from campaign_manager.models import Base

    url = os.environ.get("TEST_POSTGRES_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_POSTGRES_DATABASE_URL for real concurrent acceptance")
    schema = "ugc_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    pg = create_engine(url, connect_args={"options": "-csearch_path=" + schema})
    try:
        Base.metadata.create_all(pg, tables=[Campaign.__table__, Creator.__table__, UGCOffer.__table__])
        monkeypatch.setattr(db, "_engine", pg)
        monkeypatch.setattr(db, "_SessionLocal", sessionmaker(bind=pg))
        with db.get_session() as s, s.begin():
            c = Campaign(title="Race", slug="song", official_sound="234")
            s.add(c)
            s.flush()
            s.add(Creator(campaign_id=c.id, username="maya", platform="tiktok",
                          posts_owed=1, total_rate=150))
        args = issue(client)
        barrier = Barrier(2)

        def submit(owner):
            tc = app.test_client()
            barrier.wait(timeout=5)
            return service(tc, "accept", **{**args, "creator_id":owner}).status_code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, ["maya-a", "maya-b"]))
        assert sorted(results) == [200, 403]
        with db.get_session() as s:
            assert s.query(UGCOffer).one().creator_id == ["maya-a", "maya-b"][results.index(200)]
    finally:
        pg.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.mark.parametrize("accepted", [True, False])
def test_same_day_rebooking_invalidates_token_and_history_status(client, db, accepted):
    args = issue(client)
    if accepted:
        assert service(client, "accept", **args).status_code == 200
    rows = db.get_creators("song")
    old = next(r for r in rows if r["platform"] == "tiktok")
    old["status"] = "removed"
    db.save_creators("song", rows)
    old.update(status="active", posts_done=3)
    db.save_creators("song", rows)
    assert service(client, "lookup", **args).status_code == 404
    assert service(client, "accept", **args).status_code == 404
    assert staff(client, "status").json["state"] == "none"
    new = issue(client)
    assert service(client, "accept", **{**new, "creator_id":"next"}).status_code == 200
    previous = service(client, "history", creator_id="creator-a").json["offers"]
    if accepted:
        assert previous[0]["status_unavailable"]
        assert previous[0]["posts_done"] == 0 and not previous[0]["paid"]
        assert previous[0]["revision"] == args["revision"]
    else:
        assert not previous
    assert service(client, "history", creator_id="next").json["offers"][0]["posts_done"] == 3


def test_one_stale_booking_does_not_hide_another(client, db):
    first = issue(client)
    second = {**issue(client, platform="instagram"), "platform":"instagram"}
    for args in (first, second):
        assert service(client, "accept", **args).status_code == 200
    with db.get_session() as s, s.begin():
        s.query(Creator).filter_by(platform="tiktok").one().posts_done = 2
        s.query(Creator).filter_by(platform="instagram").one().total_rate = 999
    offers = service(client, "history", creator_id="creator-a").json["offers"]
    rows = {o["platform"]:o for o in offers}
    assert rows["tiktok"]["posts_done"] == 2 and not rows["tiktok"].get("status_unavailable")
    assert rows["instagram"]["status_unavailable"] and rows["instagram"]["amount_cents"] == 14999


def test_missing_instagram_sound_does_not_use_tiktok(client, db):
    with db.get_session() as s, s.begin():
        s.query(Campaign).one().insta_sound = ""
    assert staff(client, platform="instagram").status_code == 409
