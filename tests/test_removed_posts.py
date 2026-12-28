"""A post removed from a campaign stays out of that campaign until restored.

Covers what callers see: the post identity read from a link, the Scrape Tasks
queue and bulk mark, the link lists, the new-links digest, the Cobrand
sideload batch, and the list/restore endpoints.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from campaign_manager import db
# Import registers the sideload tables before the app fixture creates tables.
import campaign_manager.services.cobrand_sideload.models  # noqa: F401
from campaign_manager.models import Campaign, CampaignRemovedPost, MatchedVideo
from campaign_manager.services.cobrand_sideload.config import SideloadConfig
from campaign_manager.services.cobrand_sideload.sync import sync_campaign
from campaign_manager.services.cobrand_sideload.types import (
    Activation, BulkCreateGroup, GetPromotionResponse, Task,
)
from campaign_manager.services.removed_posts import filter_for_upload, post_key

KEPT = "https://www.tiktok.com/@keeper/video/7300000000000000001"
GONE = "https://www.tiktok.com/@creator/video/7300000000000000002"
GONE_ID = "7300000000000000002"
SHORT = "https://vm.tiktok.com/ZMabc123/"


@pytest.mark.parametrize("url, key", [
    ("https://www.tiktok.com/@creator/video/7301", ("tiktok", "7301")),
    ("https://www.tiktok.com/@Other.Name/video/7301", ("tiktok", "7301")),
    ("https://www.tiktok.com/@/video/7301", ("tiktok", "7301")),
    ("https://www.tiktok.com/@MS4wLjABAAAAsecuid/video/7301", ("tiktok", "7301")),
    ("https://tiktok.com/@creator/video/7301", ("tiktok", "7301")),
    ("https://m.tiktok.com/@creator/video/7301/", ("tiktok", "7301")),
    ("www.tiktok.com/@creator/video/7301", ("tiktok", "7301")),
    ("https://www.tiktok.com/@creator/video/7301?is_from_webapp=1&sender_device=pc", ("tiktok", "7301")),
    ("https://www.tiktok.com/@creator/video/7301#comments", ("tiktok", "7301")),
    ("https://www.tiktok.com/@creator/photo/7301", ("tiktok", "7301")),
    ("  https://www.tiktok.com/@creator/video/7301\n", ("tiktok", "7301")),
    ("https://www.instagram.com/p/DAbc_12-xyZ/", ("instagram", "DAbc_12-xyZ")),
    ("https://www.instagram.com/reel/DAbc_12-xyZ/?igsh=abc", ("instagram", "DAbc_12-xyZ")),
    ("https://instagram.com/reels/DAbc_12-xyZ", ("instagram", "DAbc_12-xyZ")),
    ("https://www.instagram.com/tv/DAbc_12-xyZ/", ("instagram", "DAbc_12-xyZ")),
    ("https://www.instagram.com/some.user/reel/DAbc_12-xyZ/", ("instagram", "DAbc_12-xyZ")),
    # No readable post id: short links are never resolved here.
    (SHORT, (None, None)),
    ("https://www.tiktok.com/t/ZTabc123/", (None, None)),
    ("https://www.tiktok.com/@creator", (None, None)),
    ("https://www.tiktok.com/@creator/video/abc", (None, None)),
    ("https://www.tiktok.com/music/original-sound-7301", (None, None)),
    ("https://www.instagram.com/reels/audio/1234567890/", (None, None)),
    ("https://www.instagram.com/some.user/", (None, None)),
    # A look-alike host is not the platform.
    ("https://nottiktok.com/@creator/video/7301", (None, None)),
    ("https://example.com/?next=https://www.tiktok.com/@creator/video/7301", (None, None)),
    ("", (None, None)),
    (None, (None, None)),
    (7301, (None, None)),
])
def test_post_key_reads_the_post_id_not_the_url(url, key):
    assert post_key(url) == key


def _campaign(slug, urls, **fields):
    with db.get_session() as s:
        camp = Campaign(slug=slug, title=slug, artist="Artist", song="Song", **fields)
        s.add(camp)
        s.flush()
        for url in urls:
            s.add(MatchedVideo(campaign_id=camp.id, url=url, account="@creator", match_strategy="sound_id"))
        s.commit()
        return camp.id


def _remove(campaign_id, post_id=GONE_ID, platform="tiktok", removed_at=None, **fields):
    with db.get_session() as s:
        row = CampaignRemovedPost(
            campaign_id=campaign_id, platform=platform, post_id=post_id,
            removed_at=removed_at or datetime(2026, 12, 28, 12, 0), **fields,
        )
        s.add(row)
        s.commit()
        return row.id


def _queue_urls(client, slug):
    body = client.get("/api/scrape-tasks/queue").get_json()
    shown = {c["slug"]: c for c in body["campaigns"]}
    urls = [v["url"] for v in shown[slug]["videos"]] if slug in shown else []
    # The counts must agree with what is shown.
    assert body["total_untracked"] == sum(len(c["videos"]) for c in body["campaigns"])
    assert all(c["untracked_count"] == len(c["videos"]) for c in body["campaigns"])
    return urls


def test_removal_covers_one_campaign_only(client):
    first = _campaign("first", [KEPT, GONE])
    second = _campaign("second", [GONE])
    _remove(first)

    assert filter_for_upload(first, [KEPT, GONE], "test") == ([KEPT], [GONE])
    assert filter_for_upload(second, [GONE], "test") == ([GONE], [])
    assert _queue_urls(client, "first") == [KEPT]
    assert _queue_urls(client, "second") == [GONE]


def test_upload_check_matches_the_post_under_any_link_form(client, caplog):
    camp = _campaign("first", [])
    _remove(camp)
    other_forms = [
        "https://www.tiktok.com/@renamed/video/" + GONE_ID,
        "https://m.tiktok.com/@/photo/" + GONE_ID + "?lang=en",
    ]
    with caplog.at_level("WARNING"):
        allowed, skipped = filter_for_upload(camp, [KEPT, *other_forms, SHORT], "unit-test-path")

    assert allowed == [KEPT]
    # A link with no readable post id cannot be shown to be safe, so it is held back too.
    assert skipped == [*other_forms, SHORT]
    lines = [r.getMessage() for r in caplog.records if "removed-posts" in r.getMessage()]
    assert len(lines) == 3
    assert all("unit-test-path" in line and f"campaign {camp}" in line for line in lines)
    assert sum("removed from this campaign" in line for line in lines) == 2
    assert sum("no readable post id" in line for line in lines) == 1
    assert not any("lang=en" in line or "ZMabc123" in line for line in lines)


def test_queue_hides_a_removed_post_and_shows_it_again_after_restore(client):
    camp = _campaign("first", [KEPT, GONE, SHORT])
    removed_id = _remove(camp)

    # The row with no readable id is not matched as removed, so it stays visible.
    assert sorted(_queue_urls(client, "first")) == sorted([KEPT, SHORT])

    assert client.post(f"/api/campaign/first/removed-posts/{removed_id}/restore").status_code == 200
    assert sorted(_queue_urls(client, "first")) == sorted([KEPT, GONE, SHORT])


def test_mark_campaign_tracked_skips_a_removed_post(client):
    camp = _campaign("first", [KEPT, GONE])
    _remove(camp)

    body = client.post("/api/scrape-tasks/mark-campaign-tracked", json={"slug": "first"}).get_json()

    assert body["marked_tracked"] == 1
    with db.get_session() as s:
        tracked = {v.url: v.tracked_at is not None for v in s.query(MatchedVideo).filter_by(campaign_id=camp)}
    assert tracked == {KEPT: True, GONE: False}


def test_link_lists_leave_out_a_removed_post(client):
    camp = _campaign("first", [KEPT, GONE])
    _remove(camp)

    links = client.get("/api/campaign/first/links").get_json()
    detail = client.get("/api/campaign/first").get_json()

    assert [v["url"] for v in links["videos"]] == [KEPT]
    assert [v["url"] for v in detail["matched_videos"]] == [KEPT]


def test_new_links_digest_leaves_out_a_removed_post_but_still_stores_it(client, monkeypatch):
    from campaign_manager.services import matching, scheduler, tracker_discovery

    camp = _campaign("first", [], start_date="2026-12-01")
    _remove(camp)
    fresh = [
        {"url": KEPT, "account": "@keeper", "timestamp": "2026-12-20T10:00:00", "views": 10, "likes": 1},
        # Same post as the removal, under a new handle.
        {"url": "https://www.tiktok.com/@renamed/video/" + GONE_ID, "account": "@creator",
         "timestamp": "2026-12-20T10:00:00", "views": 20, "likes": 2},
    ]
    stored = {}
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (None, lambda *a: None))
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: [
        {"username": "creator", "platform": "tiktok", "status": "active"}])
    monkeypatch.setattr(scheduler._db, "get_matched_videos", lambda slug: [])
    monkeypatch.setattr(scheduler._db, "replace_matched_videos", lambda slug, rows: stored.__setitem__("rows", rows))
    monkeypatch.setattr(scheduler._db, "save_creators", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "update_campaign_stats", lambda slug, views, likes: None)
    monkeypatch.setattr(scheduler._db, "save_scrape_log", lambda slug, row: None)
    monkeypatch.setattr(matching, "match_videos", lambda videos, *args, **kw: videos)
    monkeypatch.setattr(matching, "discover_original_sounds", lambda *args, **kw: ([], []))
    monkeypatch.setattr(tracker_discovery, "find_trackers_for_campaign", lambda meta: [])

    result = scheduler._refresh_single_campaign(
        "first", {"sound_id": "123456789012345", "start_date": "2026-12-01"},
        shared_videos={"creator": fresh},
    )

    assert [link["url"] for link in result["new_match_links"]] == [KEPT]
    assert {v["url"] for v in stored["rows"]} == {v["url"] for v in fresh}


class _FakeCobrand:
    """Stands in for the Cobrand client; records what would be uploaded."""

    def __init__(self):
        self.uploaded = None

    def get_promotion(self, promotion_id):
        return GetPromotionResponse(
            id=promotion_id, name="P", status="active",
            activations=[Activation(id="act-1", name="Song", artist_name="Artist")],
        )

    def bulk_upload(self, activation_id, urls):
        self.uploaded = list(urls)
        return "group-1"

    def list_bulk_create_groups(self, activation_id, limit=99, offset=0):
        tasks = [Task(id=f"t-{i}", url=u, status="SUCCESS", collaboration_id="c", submission_id="s")
                 for i, u in enumerate(self.uploaded)]
        return [BulkCreateGroup(id="group-1", activation_id=activation_id, total_count=len(tasks),
                                pending_count=0, success_count=len(tasks), failure_count=0, tasks=tasks)]


def test_sideload_does_not_upload_a_removed_post(client):
    camp = _campaign("first", [], cobrand_promotion_id="promo-1", start_date="2020-01-01")
    with db.get_session() as s:
        for url in (KEPT, GONE):
            s.add(MatchedVideo(campaign_id=camp, url=url, timestamp="2024-01-01T00:00:00", upload_date="20240101"))
        s.commit()
    _remove(camp)
    cobrand = _FakeCobrand()
    config = SideloadConfig(enabled=True, poll_interval_seconds=0.0, poll_max_attempts=2)

    dry = sync_campaign("first", config=config, client=cobrand, dry_run=True)
    assert [o.url for o in dry.outcomes] == [KEPT]
    assert cobrand.uploaded is None

    report = sync_campaign("first", config=config, client=cobrand, sleep=lambda _d: None)

    assert cobrand.uploaded == [KEPT]
    assert (report.uploaded, report.succeeded, report.skipped_removed) == (1, 1, 1)
    with db.get_session() as s:
        assert s.query(MatchedVideo).filter_by(campaign_id=camp, url=GONE).one().tracked_at is None


def test_removed_posts_list_shows_active_removals_newest_first(client):
    camp = _campaign("first", [])
    other = _campaign("second", [])
    older = _remove(camp, post_id="1", removed_at=datetime(2026, 12, 1), url=GONE, removed_by="cobrand", reason="gone")
    newer = _remove(camp, post_id="DAbc", platform="instagram", removed_at=datetime(2026, 12, 20))
    restored = _remove(camp, post_id="3")
    _remove(other, post_id="4")
    client.post(f"/api/campaign/first/removed-posts/{restored}/restore")

    body = client.get("/api/campaign/first/removed-posts").get_json()

    assert [r["id"] for r in body["removed"]] == [newer, older]
    assert body["removed"][1] == {
        "id": older, "platform": "tiktok", "post_id": "1", "url": GONE,
        "removed_at": "2026-12-01T00:00:00Z", "removed_by": "cobrand", "reason": "gone",
    }
    assert client.get("/api/campaign/nope/removed-posts").status_code == 404


def test_restore_keeps_the_record_and_is_safe_to_repeat(client):
    camp = _campaign("first", [])
    removed_id = _remove(camp)

    first = client.post(f"/api/campaign/first/removed-posts/{removed_id}/restore", json={"restored_by": " Eric "})
    again = client.post(f"/api/campaign/first/removed-posts/{removed_id}/restore", json={"restored_by": "someone else"})

    assert first.status_code == 200 and again.status_code == 200
    assert first.get_json()["restored"]["post_id"] == GONE_ID
    assert client.get("/api/campaign/first/removed-posts").get_json() == {"removed": []}
    with db.get_session() as s:
        row = s.query(CampaignRemovedPost).filter_by(id=removed_id).one()
        assert row.restored_at is not None
        assert row.restored_by == "Eric"


def test_restore_refuses_another_campaigns_removal_and_bad_input(client):
    camp = _campaign("first", [GONE])
    _campaign("second", [])
    removed_id = _remove(camp)
    url = f"/api/campaign/first/removed-posts/{removed_id}/restore"

    assert client.post(f"/api/campaign/second/removed-posts/{removed_id}/restore").status_code == 404
    assert client.post(f"/api/campaign/nope/removed-posts/{removed_id}/restore").status_code == 404
    assert client.post("/api/campaign/first/removed-posts/999999/restore").status_code == 404
    assert client.post("/api/campaign/first/removed-posts/99999999999999999999/restore").status_code == 404
    assert client.post("/api/campaign/first/removed-posts/abc/restore").status_code == 404
    assert client.post(url, json=["Eric"]).status_code == 400
    assert client.post(url, json={"restored_by": 7}).status_code == 400
    assert client.post(url, json={"restored_by": "x" * 101}).status_code == 400

    # Nothing above restored it: the post is still out of the queue.
    assert _queue_urls(client, "first") == []
