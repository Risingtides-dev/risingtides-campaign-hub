from datetime import datetime
from uuid import uuid4

import pytest

from campaign_manager.client_api import create_client_api
from campaign_manager.models import ClientCampaignSubmission

BRIEF = {
    "artist": "Test Artist",
    "song": "Test Song",
    "sound_url": "https://www.tiktok.com/music/Test-Song-123",
    "brief": "Collect creator videos for the release.",
}
HEADERS = {"Authorization": "Bearer pilot-secret", "Idempotency-Key": "release-1"}
BASE = "/api/v1/campaigns"


@pytest.fixture
def pilot(db):
    return create_client_api({
        "TESTING": True,
        "DATABASE_URL": "",
        "CLIENT_CAMPAIGN_ID": "pilot",
        "CLIENT_CAMPAIGN_API_KEY": "pilot-secret",
    })


def test_isolation_and_auth(pilot, db):
    client = pilot.test_client()
    assert client.post(BASE, json=BRIEF).status_code == 401
    assert client.post(BASE, json=BRIEF, headers={**HEADERS, "Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/campaigns", headers=HEADERS).status_code == 404
    assert client.get("/api/cron/status", headers=HEADERS).status_code == 404
    assert client.get("/").status_code == 404
    assert client.get("/health").status_code == 200
    with db.get_session() as session:
        row = ClientCampaignSubmission(
            id=str(uuid4()), client_id="another-client", idempotency_key="release-1",
            brief=BRIEF, created_at=datetime.now(),
        )
        session.add(row)
        session.flush()
        other_id = row.id
        session.commit()
    unknown = client.get(f"{BASE}/{uuid4()}", headers=HEADERS)
    foreign = client.get(f"{BASE}/{other_id}", headers=HEADERS)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json == unknown.json
    assert client.post(BASE, json=BRIEF, headers=HEADERS).status_code == 201


def test_submit_retry_and_validation(pilot):
    client = pilot.test_client()
    assert client.post(BASE, json=BRIEF, headers={"Authorization": HEADERS["Authorization"]}).status_code == 400
    assert client.post(BASE, json={**BRIEF, "campaign_id": "foreign"}, headers=HEADERS).status_code == 400
    assert client.post(BASE, json={**BRIEF, "sound_url": "https://tiktok.com@example.com/x"}, headers=HEADERS).status_code == 400
    assert client.post(BASE, data="{" + " " * 16_384, content_type="application/json", headers=HEADERS).status_code == 413
    response = client.post(BASE, json=BRIEF, headers=HEADERS)
    assert response.status_code == 201
    assert response.json["status"] == "pending_review"
    path = response.headers["Location"]
    assert path == f"{BASE}/{response.json['id']}"
    replay = client.post(BASE, json=BRIEF, headers=HEADERS)
    assert replay.status_code == 200
    assert replay.json == response.json
    assert client.post(BASE, json={**BRIEF, "song": "Changed"}, headers=HEADERS).status_code == 409
    tracking = client.get(path, headers=HEADERS)
    assert tracking.json == {**response.json, "tracking": None}
    assert tracking.headers["Cache-Control"] == "no-store"


def test_staff_review_and_tracking(pilot, app, db):
    client = pilot.test_client()
    runner = app.test_cli_runner()
    db.save_campaign("pilot-release", {"title": "Pilot Release", "start_date": "2026-11-01", "budget": 123})
    db.save_matched_videos("pilot-release", [
        {"url": "https://www.tiktok.com/@test/video/1?private=example#fragment", "upload_date": "20261102", "views": 50, "likes": 3},
        {"url": "https://www.tiktok.com/@test/video/2", "upload_date": "20261030", "views": 500},
    ])
    created = client.post(BASE, json=BRIEF, headers=HEADERS)
    submission_id = created.json["id"]
    assert submission_id in runner.invoke(args=["client-campaigns", "pending"]).output
    approve = runner.invoke(args=["client-campaigns", "review", submission_id, "--campaign", "pilot-release"])
    assert approve.exit_code == 0, approve.output
    tracked = client.get(created.headers["Location"], headers=HEADERS)
    assert tracked.json["status"] == "approved"
    assert tracked.json["tracking"]["total_views"] == 50
    assert tracked.json["tracking"]["post_count"] == 1
    assert "budget" not in tracked.json["tracking"]
    assert tracked.json["tracking"]["top_posts"] == [{
        "url": "https://www.tiktok.com/@test/video/1", "platform": "tiktok",
        "views": 50, "likes": 3, "upload_date": "20261102",
    }]
    assert tracked.json["tracking"]["posts"] == tracked.json["tracking"]["top_posts"]

    second = client.post(BASE, json=BRIEF, headers={**HEADERS, "Idempotency-Key": "release-2"})
    second_id = second.json["id"]
    duplicate = runner.invoke(args=["client-campaigns", "review", second_id, "--campaign", "pilot-release"])
    assert duplicate.exit_code == 1
    reject = runner.invoke(args=["client-campaigns", "review", second_id, "--reject"])
    assert reject.exit_code == 0, reject.output
    assert client.get(second.headers["Location"], headers=HEADERS).json["status"] == "rejected"


def test_staff_link_and_list_cover_every_owned_campaign(pilot, app, db):
    client = pilot.test_client()
    runner = app.test_cli_runner()
    assert client.get(BASE).status_code == 401
    assert client.get(BASE, headers=HEADERS).json == {"campaigns": []}

    db.save_campaign("big-release", {
        "title": "Big Release", "artist": "Big Artist", "song": "Big Song",
        "start_date": "2026-11-01", "budget": 999,
    })
    db.save_matched_videos("big-release", [
        {"url": f"https://www.tiktok.com/@creator/video/{n}", "upload_date": "20261105", "views": n, "likes": 1}
        for n in range(1, 13)
    ] + [
        {"url": "https://www.instagram.com/reel/abc/?igsh=tracking", "upload_date": "20261106", "views": 100, "likes": 2},
        {"url": "https://www.tiktok.com/@creator/video/99", "upload_date": "20261020", "views": 5000},
        {"url": "http://internal.example/post", "upload_date": "20261106", "views": 7},
    ])
    db.save_campaign("other-client-release", {"title": "Other", "start_date": "2026-11-01"})

    assert runner.invoke(args=["client-campaigns", "link", "missing", "--client", "pilot"]).exit_code == 1
    assert runner.invoke(args=["client-campaigns", "link", "big-release"]).exit_code == 2
    linked = runner.invoke(args=["client-campaigns", "link", "big-release", "--client", "pilot"])
    assert linked.exit_code == 0, linked.output
    linked_id = linked.output.strip()
    assert runner.invoke(args=["client-campaigns", "link", "big-release", "--client", "pilot"]).exit_code == 1
    other = runner.invoke(args=["client-campaigns", "link", "other-client-release", "--client", "someone-else"])
    assert other.exit_code == 0, other.output
    pending = client.post(BASE, json=BRIEF, headers=HEADERS).json

    listing = client.get(BASE, headers=HEADERS)
    assert listing.headers["Cache-Control"] == "no-store"
    rows = listing.json["campaigns"]
    assert [row["id"] for row in rows] == [linked_id, pending["id"]]
    assert rows[0]["status"] == "approved"
    assert (rows[0]["artist"], rows[0]["song"]) == ("Big Artist", "Big Song")
    assert rows[0]["tracking"]["post_count"] == 14
    assert rows[0]["tracking"]["total_views"] == 78 + 100 + 7
    assert "posts" not in rows[0]["tracking"] and "top_posts" not in rows[0]["tracking"]
    assert rows[1] == {**pending, "tracking": None}
    assert client.get(f"{BASE}/{other.output.strip()}", headers=HEADERS).status_code == 404

    detail = client.get(f"{BASE}/{linked_id}", headers=HEADERS).json["tracking"]
    assert len(detail["top_posts"]) == 10
    assert len(detail["posts"]) == 13
    assert detail["posts"][0] == {
        "url": "https://www.instagram.com/reel/abc/", "platform": "instagram",
        "views": 100, "likes": 2, "upload_date": "20261106",
    }
    assert all(post["url"].startswith("https://www.") for post in detail["posts"])
    assert "budget" not in str(detail)


def test_key_rotation_preserves_ownership_and_disabled_service_fails_closed(pilot):
    client = pilot.test_client()
    path = client.post(BASE, json=BRIEF, headers=HEADERS).headers["Location"]
    pilot.config["CLIENT_CAMPAIGN_API_KEY"] = "rotated-secret"
    assert client.get(path, headers=HEADERS).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer rotated-secret"}).status_code == 200

    pilot.config["CLIENT_CAMPAIGN_API_KEY"] = ""
    assert client.post(BASE, json=BRIEF, headers=HEADERS).status_code == 503
    assert client.get("/health").status_code == 503


def test_postgres_parallel_replays(monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from campaign_manager import db
    from campaign_manager.models import Campaign

    database_url = os.environ.get("TEST_POSTGRES_DATABASE_URL")
    if not database_url:
        pytest.skip("set TEST_POSTGRES_DATABASE_URL for PostgreSQL replay regression")
    schema = f"client_pilot_{uuid4().hex}"
    admin = create_engine(database_url)
    engine = create_engine(database_url, connect_args={"options": f"-c search_path={schema}"})
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        Campaign.__table__.create(engine)
        ClientCampaignSubmission.__table__.create(engine)
        monkeypatch.setattr(db, "_engine", engine)
        monkeypatch.setattr(db, "_SessionLocal", sessionmaker(bind=engine))
        app = create_client_api({
            "TESTING": True,
            "DATABASE_URL": "",
            "CLIENT_CAMPAIGN_ID": "pilot",
            "CLIENT_CAMPAIGN_API_KEY": "pilot-secret",
        })
        barrier = Barrier(4)

        def submit_once(_):
            barrier.wait(timeout=10)
            response = app.test_client().post(BASE, json=BRIEF, headers=HEADERS)
            return response.status_code, response.json["id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit_once, range(4)))
        assert sorted(status for status, _ in results) == [200, 200, 200, 201]
        assert len({submission_id for _, submission_id in results}) == 1
        with db.get_session() as session:
            assert session.query(ClientCampaignSubmission).count() == 1
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_read_only_client_can_read_but_not_submit(pilot, app, db):
    client = pilot.test_client()
    runner = app.test_cli_runner()
    db.save_campaign("read-only-release", {"title": "Read Only", "start_date": "2026-11-01"})
    linked = runner.invoke(args=["client-campaigns", "link", "read-only-release", "--client", "pilot"])
    assert linked.exit_code == 0, linked.output
    pilot.config["CLIENT_CAMPAIGN_READ_ONLY"] = True
    assert client.post(BASE, json=BRIEF, headers=HEADERS).status_code == 403
    assert client.post(BASE, json=BRIEF).status_code == 401
    assert [row["id"] for row in client.get(BASE, headers=HEADERS).json["campaigns"]] == [linked.output.strip()]
    assert client.get(f"{BASE}/{linked.output.strip()}", headers=HEADERS).status_code == 200
