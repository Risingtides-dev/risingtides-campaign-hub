"""Tests for campaign_manager.services.notion."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from campaign_manager.services import notion as notion_module
from campaign_manager.services.notion import (
    _get_date,
    _get_email,
    _get_multi_select,
    _get_number,
    _get_rich_text,
    _get_select,
    _get_status,
    _get_title,
    _get_url,
    _parse_platform_split,
    query_new_clients,
    resolve_data_source_id,
)


class TestPropExtractors:
    def test_title_concatenates_segments(self):
        assert _get_title({"title": [
            {"plain_text": "Hello "},
            {"plain_text": "World"},
        ]}) == "Hello World"

    def test_title_empty_when_missing(self):
        assert _get_title({}) == ""

    def test_rich_text_concatenates(self):
        assert _get_rich_text({"rich_text": [
            {"plain_text": "Foo"},
            {"plain_text": "Bar"},
        ]}) == "FooBar"

    def test_select_returns_name(self):
        assert _get_select({"select": {"name": "Option A"}}) == "Option A"

    def test_select_empty_when_null(self):
        assert _get_select({"select": None}) == ""

    def test_multi_select_returns_names(self):
        prop = {"multi_select": [{"name": "x"}, {"name": "y"}]}
        assert _get_multi_select(prop) == ["x", "y"]

    def test_status_returns_name(self):
        assert _get_status({"status": {"name": "Client"}}) == "Client"

    def test_status_empty_when_none(self):
        assert _get_status({"status": None}) == ""

    def test_url_passthrough(self):
        assert _get_url({"url": "https://x"}) == "https://x"

    def test_url_handles_none(self):
        assert _get_url({"url": None}) == ""

    def test_date_returns_start(self):
        assert _get_date({"date": {"start": "2026-03-01"}}) == "2026-03-01"

    def test_date_handles_null(self):
        assert _get_date({"date": None}) == ""

    def test_number_returns_value(self):
        assert _get_number({"number": 100}) == 100

    def test_number_handles_missing(self):
        assert _get_number({}) is None

    def test_email_handles_none(self):
        assert _get_email({"email": None}) == ""


class TestParsePlatformSplit:
    def test_parses_both_platforms(self):
        result = _parse_platform_split(["70%"], ["30%"])
        assert result == {"tiktok": 70, "instagram": 30}

    def test_handles_empty_lists(self):
        assert _parse_platform_split([], []) == {}

    def test_skips_unparseable_values(self):
        result = _parse_platform_split(["bad"], ["50%"])
        # tiktok gets dropped (couldn't parse), instagram present
        assert "tiktok" not in result
        assert result["instagram"] == 50


class TestResolveDataSourceId:
    @pytest.fixture(autouse=True)
    def _clean_cache(self, monkeypatch):
        monkeypatch.setattr(notion_module, "_data_source_cache", {})
        monkeypatch.delenv("MY_DS_OVERRIDE", raising=False)

    def test_env_override_wins_without_http(self, monkeypatch):
        monkeypatch.setenv("MY_DS_OVERRIDE", "ds-pinned")
        with patch("campaign_manager.services.notion.requests.get") as get:
            assert resolve_data_source_id("db-1", env_override="MY_DS_OVERRIDE") == "ds-pinned"
            get.assert_not_called()

    def test_picks_first_listed_source_and_caches(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "data_sources": [
                {"id": "ds-real", "name": "Rising Tides CRM"},
                {"id": "ds-empty", "name": "New data source"},
            ]
        }
        with patch("campaign_manager.services.notion.requests.get", return_value=resp) as get:
            assert resolve_data_source_id("db-1") == "ds-real"
            # Second call hits the cache, not the API
            assert resolve_data_source_id("db-1") == "ds-real"
            assert get.call_count == 1

    def test_returns_empty_on_http_error(self):
        resp = MagicMock(status_code=404, text="not found")
        with patch("campaign_manager.services.notion.requests.get", return_value=resp):
            assert resolve_data_source_id("db-1") == ""

    def test_returns_empty_when_no_sources(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"data_sources": []}
        with patch("campaign_manager.services.notion.requests.get", return_value=resp):
            assert resolve_data_source_id("db-1") == ""


class TestQueryNewClients:
    @pytest.fixture(autouse=True)
    def _pin_data_source(self, monkeypatch):
        # Pin the CRM data source so query_new_clients never issues the
        # resolution GET — these tests only stub requests.post.
        monkeypatch.setenv("NOTION_CRM_DATA_SOURCE_ID", "ds-crm-test")
        monkeypatch.setattr(notion_module, "_data_source_cache", {})

    def test_returns_empty_when_no_api_key(self, monkeypatch):
        monkeypatch.delenv("NOTION_API_KEY", raising=False)
        assert query_new_clients(set()) == []

    def test_queries_the_pinned_data_source(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": []}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp) as post:
            query_new_clients(set())
        assert post.call_args[0][0].endswith("/data_sources/ds-crm-test/query")

    def test_follows_every_page_newest_edited_first(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        pages = [
            {"results": [{"id": "p1", "properties": {"Content Niche Targets": {"multi_select": []}}}],
             "has_more": True, "next_cursor": "c2"},
            {"results": [{"id": "p2", "properties": {"Types of Content Creators": {
                "multi_select": [{"name": "Legacy"}]}}},
                {"id": "p3", "properties": {"Content Niche Targets": {"multi_select": None},
                                            "Types of Content Creators": {"multi_select": [{"name": "L"}]}}},
                {"id": "p4", "properties": {}}],
             "has_more": False, "next_cursor": None},
        ]
        resps = [MagicMock(status_code=200, **{"json.return_value": p}) for p in pages]
        with patch("campaign_manager.services.notion.requests.post", side_effect=resps) as post:
            out = query_new_clients(set())
        assert [(e["notion_page_id"], e["content_types"]) for e in out] == [
            ("p1", []), ("p2", ["Legacy"]), ("p3", None), ("p4", None)]
        first, second = (c.kwargs["json"] for c in post.call_args_list)
        assert first["page_size"] == 100 and "start_cursor" not in first
        assert first["sorts"] == [{"timestamp": "last_edited_time", "direction": "descending"}]
        assert second["start_cursor"] == "c2"
        assert all(c.kwargs["timeout"] == 15 for c in post.call_args_list)

    @pytest.mark.parametrize("cursor", [None, "", 7, "c1"])
    def test_invalid_or_repeated_cursor_returns_nothing(self, monkeypatch, cursor):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        body = {"results": [{"id": "p1", "properties": {}}], "has_more": True, "next_cursor": cursor}
        resp = MagicMock(status_code=200, **{"json.return_value": body})
        first = MagicMock(status_code=200, **{"json.return_value": {**body, "next_cursor": "c1"}})
        with patch("campaign_manager.services.notion.requests.post", side_effect=[first, resp, resp]):
            assert query_new_clients(set()) == []

    def test_queries_all_client_pages(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        first = MagicMock(status_code=200)
        first.json.return_value = {
            "results": [{"id": "page-1", "properties": {}}],
            "has_more": True, "next_cursor": "next",
        }
        second = MagicMock(status_code=200)
        second.json.return_value = {
            "results": [{"id": "page-2", "properties": {}}],
            "has_more": False,
        }
        with patch.object(notion_module.requests, "post", side_effect=[first, second]) as post:
            assert [row["notion_page_id"] for row in query_new_clients(set())] == [
                "page-1", "page-2",
            ]
        assert "start_cursor" not in post.call_args_list[0].kwargs["json"]
        assert post.call_args_list[1].kwargs["json"]["start_cursor"] == "next"
        assert post.call_args_list[1].kwargs["json"]["filter"] == {
            "property": "Pipeline Status", "status": {"equals": "Client"},
        }

    @pytest.mark.parametrize("properties, expected", [
        ({}, None),
        ({"Content Niche Targets": {"multi_select": []},
          "Types of Content Creators": {"multi_select": [{"name": "Legacy"}]}}, []),
        ({"Content Niche Targets": {"rich_text": []}}, None),
        ({"Types of Content Creators": {"multi_select": [{"name": "Legacy"}]}}, ["Legacy"]),
    ])
    def test_preserves_missing_vs_explicitly_empty_categories(self, monkeypatch, properties, expected):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [{"id": "page-1", "properties": properties}]}
        with patch.object(notion_module.requests, "post", return_value=resp):
            assert query_new_clients(set())[0]["content_types"] == expected

    def test_returns_empty_on_non_200(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        resp = MagicMock(status_code=500)
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            assert query_new_clients(set()) == []

    def test_later_page_failure_discards_earlier_entries(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        first = MagicMock(status_code=200)
        first.json.return_value = {
            "results": [{"id": "page-1", "properties": {}}],
            "has_more": True, "next_cursor": "next",
        }
        with patch.object(notion_module.requests, "post", side_effect=[
            first, MagicMock(status_code=503),
        ]):
            assert query_new_clients(set()) == []

    def test_skips_already_synced_pages(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "results": [
                {"id": "page-known", "properties": {}},
            ]
        }
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            assert query_new_clients({"page-known"}) == []

    def test_builds_campaign_from_notion_page(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-1",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "Sam Barber"}]},
                "Song Name": {"rich_text": [{"plain_text": "Fever Dream"}]},
                "TikTok Sound Link": {
                    "url": "https://www.tiktok.com/music/Fever-1234567890123456"
                },
                "Insta Sound Link": {"url": ""},
                "Co Brand Link": {"url": "https://cobrand.com/promo/x"},
                "Desired Start Date": {"date": {"start": "2026-04-01"}},
                "Media Spend": {"number": 5000},
                "Campaign Stage": {"status": {"name": "Active"}},
                "Round": {"select": {"name": "R1"}},
                "Label/Distro Partner": {
                    "rich_text": [{"plain_text": "Warner"}]
                },
                "Project Lead": {"multi_select": [{"name": "Johnny"}]},
                "Key Contact Email": {"email": "client@example.com"},
                "Types of Content Creators": {
                    "multi_select": [{"name": "UGC"}]
                },
                "TikTok": {"multi_select": [{"name": "70%"}]},
                "Instagram": {"multi_select": [{"name": "30%"}]},
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())

        assert len(results) == 1
        camp = results[0]
        assert camp["notion_page_id"] == "page-1"
        assert camp["title"] == "Sam Barber - Fever Dream"
        assert camp["slug"] == "sam_barber_fever_dream"
        assert camp["sound_id"] == "1234567890123456"
        assert camp["budget"] == 5000.0
        assert camp["source"] == "notion"
        assert camp["platform_split"] == {"tiktok": 70, "instagram": 30}
        assert camp["project_lead"] == ["Johnny"]

    def test_falls_back_to_artist_only_title(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-2",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "Solo Artist"}]},
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["title"] == "Solo Artist"

    def test_falls_back_to_untitled_when_artist_and_song_missing(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {"id": "page-abcdefgh-rest", "properties": {}}
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["title"].startswith("Untitled (")

    def test_follows_pagination_cursor(self, monkeypatch):
        """Two pages of results are both included in the returned list."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page1 = {"id": "page-p1", "properties": {"Artist Name": {"title": [{"plain_text": "A1"}]}}}
        page2 = {"id": "page-p2", "properties": {"Artist Name": {"title": [{"plain_text": "A2"}]}}}
        resp1 = MagicMock(status_code=200)
        resp1.json.return_value = {"results": [page1], "has_more": True, "next_cursor": "cur-abc"}
        resp2 = MagicMock(status_code=200)
        resp2.json.return_value = {"results": [page2], "has_more": False}
        with patch("campaign_manager.services.notion.requests.post", side_effect=[resp1, resp2]) as post:
            results = query_new_clients(set())
        assert len(results) == 2
        # Second call must carry the cursor
        second_payload = post.call_args_list[1][1]["json"]
        assert second_payload["start_cursor"] == "cur-abc"

    def test_stops_pagination_on_missing_cursor(self, monkeypatch):
        """has_more=True with a null cursor yields no entries rather than a partial list."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {"id": "page-x", "properties": {}}
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page], "has_more": True, "next_cursor": None}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp) as post:
            results = query_new_clients(set())
        # Should have made exactly one call and stopped
        assert post.call_count == 1
        assert results == []

    def test_canonical_property_returns_none_when_absent(self, monkeypatch):
        """Absent Content Niche Targets -> content_types is None, not []."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-no-niche",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "X"}]},
                # No "Content Niche Targets" key at all
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["content_types"] is None

    def test_canonical_property_returns_empty_list_when_explicit_empty(self, monkeypatch):
        """Explicit empty multi_select -> content_types is [], not None."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-empty-niche",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "X"}]},
                "Content Niche Targets": {"multi_select": []},
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["content_types"] == []

    def test_canonical_property_wins_over_legacy(self, monkeypatch):
        """When both properties present, canonical value is used."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-both",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "X"}]},
                "Content Niche Targets": {"multi_select": [{"name": "POV"}]},
                "Types of Content Creators": {"multi_select": [{"name": "UGC"}]},
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["content_types"] == ["POV"]

    def test_legacy_fallback_used_when_canonical_absent(self, monkeypatch):
        """When only legacy property present, its value is used."""
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        page = {
            "id": "page-legacy",
            "properties": {
                "Artist Name": {"title": [{"plain_text": "X"}]},
                "Types of Content Creators": {"multi_select": [{"name": "UGC"}]},
            },
        }
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"results": [page]}
        with patch("campaign_manager.services.notion.requests.post", return_value=resp):
            results = query_new_clients(set())
        assert results[0]["content_types"] == ["UGC"]
