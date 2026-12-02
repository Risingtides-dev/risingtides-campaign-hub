"""The client API must report exactly what the campaign's tracker shows.

WVE found the API listing 91 of a tracker's 186 posts with stale views: the
report built its post list from the scraper's matches and the tracker overlay
never matched because the tracker drops ``www.`` from URLs.
"""
from types import SimpleNamespace

from campaign_manager import db
from campaign_manager.blueprints.client_campaigns import tracking_response
from campaign_manager.services import campaign_report, campaign_stats
from campaign_manager.services.campaign_stats import _normalize_url, overlay_video_stats
from campaign_manager.services.tides_tracker import Submission, _parse_submission


def _tracker_video(video_id, views, likes, published="2026-11-11T20:02:07Z"):
    return _parse_submission({
        "platform": "TIKTOK",
        "username": f"creator{video_id}",
        "video_url": f"https://tiktok.com/@creator{video_id}/video/{video_id}",
        "views": views,
        "likes": likes,
        "published_at": published,
    })


def _report(monkeypatch, *, scraper_rows, submissions, source="api"):
    monkeypatch.setattr(db, "is_active", lambda: True)
    monkeypatch.setattr(db, "get_campaign", lambda slug: {
        "slug": slug, "title": "T", "artist": "A", "song": "S",
        "start_date": "2026-11-10", "tracker_campaign_id": "t-1",
    })
    monkeypatch.setattr(db, "list_campaigns", lambda **kw: [])
    monkeypatch.setattr(db, "get_matched_videos", lambda slug: scraper_rows)
    monkeypatch.setattr(campaign_stats, "get_campaign_stats", lambda *a, **kw: SimpleNamespace(
        submissions=submissions, source=source, stale_since="", fetched_at="2026-12-02T18:00:00Z",
    ))
    return campaign_report.build_report("c", summary_only=True)


def test_tracker_posts_are_the_post_list_with_live_numbers(monkeypatch):
    tracker = [_tracker_video(i, views=1000 * i, likes=i) for i in range(1, 6)]
    scraper = [
        # Found by the scraper, on the tracker, with stale numbers.
        {"url": "https://www.tiktok.com/@creator1/video/1", "account": "@creator1",
         "upload_date": "20261111", "views": 7, "likes": 0},
        # Found by the scraper but not on this campaign's tracker.
        {"url": "https://www.tiktok.com/@other/video/99", "account": "@other",
         "upload_date": "20261111", "views": 50_000, "likes": 9},
    ]
    report = _report(monkeypatch, scraper_rows=scraper, submissions=tracker)
    out = tracking_response(report, include_posts=True)

    assert out["post_count"] == 5
    assert out["total_views"] == sum(1000 * i for i in range(1, 6))
    assert out["total_likes"] == 15
    assert {p["url"] for p in out["posts"]} == {
        f"https://tiktok.com/@creator{i}/video/{i}" for i in range(1, 6)
    }
    assert all(p["upload_date"] == "20261111" for p in out["posts"])
    assert all(p["platform"] == "tiktok" for p in out["posts"])
    assert [p["views"] for p in out["posts"]] == [5000, 4000, 3000, 2000, 1000]


def test_cached_tracker_is_still_authoritative(monkeypatch):
    tracker = [_tracker_video(1, views=10, likes=1)]
    report = _report(monkeypatch, scraper_rows=[], submissions=tracker, source="api_cached")
    assert report["headline"]["post_count"] == 1
    assert report["headline"]["total_views"] == 10


def test_scraper_rows_are_used_only_without_a_tracker(monkeypatch):
    scraper = [{"url": "https://www.tiktok.com/@a/video/1", "account": "@a",
                "upload_date": "20261112", "views": 30, "likes": 3}]
    synthesized = [Submission(video_url=scraper[0]["url"], views=30, likes=3)]
    report = _report(monkeypatch, scraper_rows=scraper, submissions=synthesized,
                     source="scraper_fallback")
    assert report["headline"]["post_count"] == 1
    assert report["headline"]["total_views"] == 30


def test_duplicate_tracker_rows_count_once(monkeypatch):
    tracker = [_tracker_video(1, 10, 1), _tracker_video(1, 10, 1)]
    report = _report(monkeypatch, scraper_rows=[], submissions=tracker)
    assert report["headline"]["post_count"] == 1


def test_tracker_published_at_is_the_post_date():
    assert _tracker_video(1, 1, 1, published="2026-11-14T03:00:00Z").posted_at.startswith("2026-11-14")
    assert campaign_report._upload_date("2026-11-14T03:00:00Z") == "20261114"
    assert campaign_report._upload_date("") == ""
    assert campaign_report._upload_date("garbage") == ""


def test_overlay_matches_tracker_urls_without_www():
    assert _normalize_url("https://www.tiktok.com/@a/video/1/") == "https://tiktok.com/@a/video/1"
    rows = overlay_video_stats(
        [{"url": "https://www.tiktok.com/@a/video/1", "views": 7, "likes": 0}],
        [Submission(video_url="https://tiktok.com/@a/video/1", views=900, likes=40)],
    )
    assert (rows[0]["views"], rows[0]["likes"]) == (900, 40)


def test_cached_rows_without_posted_at_use_the_raw_tracker_date(monkeypatch):
    cached = Submission(
        video_url="https://tiktok.com/@a/video/1", views=5, likes=1, posted_at="",
        raw={"published_at": "2026-11-12T08:00:00Z"},
    )
    report = _report(monkeypatch, scraper_rows=[], submissions=[cached], source="api_cached")
    assert report["posts"][0]["upload_date"] == "20261112"
