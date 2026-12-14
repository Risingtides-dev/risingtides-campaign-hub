"""The TidesTracker public API pages at 100 videos with a `next_cursor`.

Both Hub readers must follow the cursor to the end; reading page 1 only made
every campaign over 100 posts show exactly 100 (2026-12-14). A failed or
looping page must fail the whole read rather than return a truncated list.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from campaign_manager.services import tides_tracker, tidestracker

TID = "123e4567-e89b-12d3-a456-426614174000"


def _videos(start: int, n: int) -> list:
    return [{"video_url": f"https://www.tiktok.com/@u/video/{i}"} for i in range(start, start + n)]


def _resp(payload, status: int = 200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    r.text = ""
    if status >= 400:
        r.raise_for_status.side_effect = requests.HTTPError(str(status))
    return r


def _pages(*payloads):
    """Fake requests.get that serves payloads in order, keyed by cursor."""
    calls = []

    def fake_get(url, params=None, **kw):
        calls.append((params or {}).get("cursor"))
        return payloads[len(calls) - 1]

    return fake_get, calls


THREE_PAGES = (
    _resp({"fetched_at": "t0", "videos": _videos(0, 100), "next_cursor": "c1"}),
    _resp({"videos": _videos(100, 100), "next_cursor": "c2"}),
    _resp({"videos": _videos(200, 23), "next_cursor": None}),
)


class TestFetchCampaignSubmissionsPagination:
    def test_follows_cursor_across_all_pages(self):
        fake, calls = _pages(*THREE_PAGES)
        with patch.object(tides_tracker.requests, "get", side_effect=fake):
            r = tides_tracker.fetch_campaign_submissions(TID)
        assert r.ok is True
        assert r.count == 223
        assert calls == [None, "c1", "c2"]
        assert r.fetched_at == "t0"

    def test_single_page_without_cursor_key(self):
        fake, calls = _pages(_resp({"videos": _videos(0, 57)}))
        with patch.object(tides_tracker.requests, "get", side_effect=fake):
            r = tides_tracker.fetch_campaign_submissions(TID)
        assert r.ok is True and r.count == 57 and calls == [None]

    def test_failed_later_page_fails_whole_fetch(self):
        fake, _ = _pages(
            _resp({"videos": _videos(0, 100), "next_cursor": "c1"}),
            _resp({}, status=502),
        )
        with patch.object(tides_tracker.requests, "get", side_effect=fake):
            r = tides_tracker.fetch_campaign_submissions(TID)
        assert r.ok is False
        assert r.error_kind == "http_5xx"
        assert r.submissions == []

    def test_repeated_cursor_is_an_error_not_a_hang(self):
        fake, _ = _pages(
            _resp({"videos": _videos(0, 100), "next_cursor": "c1"}),
            _resp({"videos": _videos(100, 100), "next_cursor": "c1"}),
        )
        with patch.object(tides_tracker.requests, "get", side_effect=fake):
            r = tides_tracker.fetch_campaign_submissions(TID)
        assert r.ok is False and r.error_kind == "pagination"


class TestGetTrackedVideosPagination:
    def setup_method(self):
        tidestracker._tracker_videos_cache.clear()

    def test_follows_cursor_across_all_pages(self):
        fake, calls = _pages(*THREE_PAGES)
        with patch.object(tidestracker._requests, "get", side_effect=fake):
            r = tidestracker.get_tracked_videos(TID, force=True)
        assert r["ok"] is True
        assert r["count"] == 223
        assert len(r["video_ids"]) == 223
        assert "222" in r["video_ids"]
        assert calls == [None, "c1", "c2"]

    def test_failed_later_page_is_not_cached_or_truncated(self):
        fake, _ = _pages(
            _resp({"videos": _videos(0, 100), "next_cursor": "c1"}),
            _resp({}, status=500),
        )
        with patch.object(tidestracker._requests, "get", side_effect=fake):
            r = tidestracker.get_tracked_videos(TID, force=True)
        assert r["ok"] is False and r["count"] == 0
        assert TID not in tidestracker._tracker_videos_cache

    def test_repeated_cursor_fails(self):
        fake, _ = _pages(
            _resp({"videos": _videos(0, 100), "next_cursor": "x"}),
            _resp({"videos": _videos(100, 100), "next_cursor": "x"}),
        )
        with patch.object(tidestracker._requests, "get", side_effect=fake):
            r = tidestracker.get_tracked_videos(TID, force=True)
        assert r["ok"] is False
