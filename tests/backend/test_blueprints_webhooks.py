"""Integration tests for the /api/webhooks endpoints."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from campaign_manager.services import notion, notion_crm_sync


pytestmark = pytest.mark.integration

_FAKE_SECRET = "a" * 32
_NOTION_HEADER = {"X-Notion-Webhook-Secret": _FAKE_SECRET}


@pytest.fixture(autouse=True)
def _set_notion_webhook_secret(monkeypatch):
    monkeypatch.setenv("NOTION_WEBHOOK_SECRET", _FAKE_SECRET)


class TestNotionWebhook:
    def test_rejects_missing_body(self, client):
        resp = client.post("/api/webhooks/notion", data="", content_type="application/json",
                           headers=_NOTION_HEADER)
        assert resp.status_code == 400

    def test_requires_artist_or_song(self, client):
        resp = client.post("/api/webhooks/notion", json={}, headers=_NOTION_HEADER)
        assert resp.status_code == 400

    def test_creates_campaign_from_artist_and_song(self, client, db):
        resp = client.post(
            "/api/webhooks/notion",
            json={
                "artist": "Sam Barber",
                "song": "Fever Dream",
                "budget": "2500",
                "tiktok_sound_link": "https://www.tiktok.com/music/X-1234567890",
            },
            headers=_NOTION_HEADER,
        )
        assert resp.status_code == 201
        body = resp.get_json()
        assert body["slug"] == "sam_barber_fever_dream"
        meta = db.get_campaign("sam_barber_fever_dream")
        assert meta["artist"] == "Sam Barber"
        assert meta["song"] == "Fever Dream"
        assert meta["budget"] == 2500.0
        assert meta["sound_id"] == "1234567890"
        assert meta["source"] == "notion"

    def test_uses_provided_title_when_supplied(self, client, db):
        resp = client.post(
            "/api/webhooks/notion",
            json={"title": "Custom Title", "artist": "A", "song": "B"},
            headers=_NOTION_HEADER,
        )
        assert resp.status_code == 201
        assert db.get_campaign(resp.get_json()["slug"])["title"] == "Custom Title"

    def test_409_for_duplicate_slug(self, client):
        body = {"artist": "X", "song": "Y"}
        client.post("/api/webhooks/notion", json=body, headers=_NOTION_HEADER)
        resp = client.post("/api/webhooks/notion", json=body, headers=_NOTION_HEADER)
        assert resp.status_code == 409

    def test_rejects_duplicate_official_sound_url(self, client):
        body = {
            "artist": "A", "song": "One",
            "tiktok_sound_link": "https://www.tiktok.com/music/shared-1234567890123456789",
        }
        assert client.post("/api/webhooks/notion", json=body, headers=_NOTION_HEADER).status_code == 201
        duplicate = client.post("/api/webhooks/notion", json={
            **body, "artist": "B", "song": "Two",
            "tiktok_sound_link": "HTTPS://WWW.TIKTOK.COM:443/music/shared-1234567890123456789#share",
        }, headers=_NOTION_HEADER)
        assert duplicate.status_code == 409
        assert duplicate.get_json()["code"] == "duplicate"

    def test_save_conflict_does_not_save_creators_or_report_success(self, client, monkeypatch):
        from campaign_manager import db

        creator_writes = []
        monkeypatch.setattr(db, "campaign_exists", lambda slug: False)
        monkeypatch.setattr(db, "save_campaign", lambda *args, **kwargs: "conflict")
        monkeypatch.setattr(db, "save_creators", lambda *args, **kwargs: creator_writes.append(args))

        response = client.post("/api/webhooks/notion", json={
            "artist": "Concurrent", "song": "Track",
            "tiktok_sound_link": "https://www.tiktok.com/music/track-1234567890123456789",
        }, headers=_NOTION_HEADER)

        assert response.status_code == 409
        assert response.get_json()["code"] == "conflict"
        assert creator_writes == []


class TestNotionSync:
    def test_duplicate_sound_url_is_skipped_without_creating_campaign(self, client, db):
        url = "https://www.tiktok.com/music/shared-1234567890123456789"
        db.save_campaign("existing", {"title": "Existing", "official_sound": url})
        entries = [{
            "notion_page_id": "page-duplicate", "title": "New - Track", "slug": "new_track",
            "artist": "New", "song": "Track", "official_sound": url, "sound_id": "1234567890123456789",
            "start_date": "", "budget": 0,
        }]
        with patch("campaign_manager.services.notion.query_new_clients", return_value=entries):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["created"] == []
        assert {item["slug"] for item in body["skipped"]} == {"new_track"}
        assert body["skipped"][0]["reason"] == "duplicate sound URL"
        assert db.get_campaign("new_track") is None

    def test_conflicted_save_is_skipped_without_creators_or_created_report(self, client, monkeypatch):
        from campaign_manager import db

        entries = [{
            "notion_page_id": "page-race", "title": "Race - Track", "slug": "race_track",
            "artist": "Race", "song": "Track", "official_sound": "", "sound_id": "",
            "start_date": "", "budget": 0,
        }]
        creator_writes = []
        monkeypatch.setattr(db, "save_campaign", lambda *args, **kwargs: "conflict")
        monkeypatch.setattr(db, "save_creators", lambda *args, **kwargs: creator_writes.append(args))
        with patch("campaign_manager.services.notion.query_new_clients", return_value=entries), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
        ):
            response = client.post("/api/webhooks/notion/sync")

        body = response.get_json()
        assert response.status_code == 200
        assert body["created"] == []
        assert body["skipped"] == [{"slug": "race_track", "reason": "campaign changed during creation"}]
        assert creator_writes == []

    def test_unexpected_save_result_is_reported_as_error_not_created(self, client, monkeypatch):
        from campaign_manager import db

        entries = [{
            "notion_page_id": "page-error", "title": "Error - Track", "slug": "error_track",
            "artist": "Error", "song": "Track", "official_sound": "", "sound_id": "",
            "start_date": "", "budget": 0,
        }]
        creator_writes = []
        monkeypatch.setattr(db, "save_campaign", lambda *args, **kwargs: "unexpected")
        monkeypatch.setattr(db, "save_creators", lambda *args, **kwargs: creator_writes.append(args))
        with patch("campaign_manager.services.notion.query_new_clients", return_value=entries), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
        ):
            response = client.post("/api/webhooks/notion/sync")

        body = response.get_json()
        assert response.status_code == 200
        assert body["ok"] is False
        assert body["created"] == []
        assert body["errors"] == [{"slug": "error_track", "reason": "campaign save failed"}]
        assert creator_writes == []

    def test_returns_empty_when_no_new_entries(self, client):
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=[],
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["created"] == []

    def test_creates_new_campaigns_and_skips_existing(self, client, db):
        entries = [
            {
                "notion_page_id": "page-1",
                "title": "A - One",
                "slug": "a_one",
                "artist": "A",
                "song": "One",
                "official_sound": "",
                "sound_id": "",
                "start_date": "2026-04-01",
                "budget": 100,
            },
            {
                "notion_page_id": "page-2",
                "title": "B - Two",
                "slug": "b_two",
                "artist": "B",
                "song": "Two",
                "official_sound": "",
                "sound_id": "",
                "start_date": "",
                "budget": 0,
            },
        ]
        # Seed an existing campaign so we exercise the skip path too.
        db.save_campaign("b_two", {"title": "B - Two", "artist": "B"})

        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {"a_one"}
        assert {s["slug"] for s in body["skipped"]} == {"b_two"}

    def test_existing_campaigns_get_content_types_refreshed_and_nothing_else(self, client, db):
        # The pre-fix reality: campaigns imported before the property-name
        # fix have empty content_types while the CRM row carries tags.
        db.save_campaign("b_two", {
            "title": "B - Two", "artist": "B", "content_types": [],
            "label": "Operator Edited Label",
        })
        entries = [
            {
                "notion_page_id": "page-2",
                "title": "B - Two",
                "slug": "b_two",
                "artist": "B",
                "song": "Two",
                "official_sound": "",
                "sound_id": "",
                "start_date": "",
                "budget": 0,
                "content_types": ["Trucktok", "POV"],
            },
        ]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ) as query:
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["created"] == []
        assert body["skipped"] == []
        assert body["refreshed"] == [{"slug": "b_two", "content_types": ["Trucktok", "POV"]}]
        meta = db.get_campaign("b_two")
        assert meta["content_types"] == ["Trucktok", "POV"]
        # Only content_types was refreshed — operator-edited fields are untouched.
        assert meta["label"] == "Operator Edited Label"
        # The sync now reads ALL client rows (add-only would never see this one).
        assert query.call_args.args[0] == set()

    def test_backfill_refreshes_existing_fleet_by_page_id_regardless_of_pipeline_status(self, client, db):
        # The real-world case: a campaign imported long ago, its CRM row no
        # longer at Pipeline Status 'Client' (782/783 rows are 'Lead'), so
        # the import funnel never sees it — but its niche targets must still
        # track the CRM.
        db.save_campaign("old_campaign", {
            "title": "Old", "notion_page_id": "page-old", "content_types": [],
        })
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=[],
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value={"content_types": ["Trucktok", "Coffee"], "internal_captions": None},
        ) as fetch:
            resp = client.post("/api/webhooks/notion/sync")
        body = resp.get_json()
        assert {"slug": "old_campaign", "content_types": ["Trucktok", "Coffee"]} in body["refreshed"]
        assert db.get_campaign("old_campaign")["content_types"] == ["Trucktok", "Coffee"]
        fetch.assert_called_once_with("page-old")

    def test_backfill_never_empties_on_unreadable_page_and_skips_unchanged(self, client, db):
        db.save_campaign("unreadable", {
            "title": "U", "notion_page_id": "page-gone", "content_types": ["Trucktok"],
        })
        db.save_campaign("already_fresh", {
            "title": "F", "notion_page_id": "page-fresh", "content_types": ["Coffee"],
        })
        def fake_fetch(page_id):
            if page_id == "page-gone":
                return None
            return {"content_types": ["Coffee"], "internal_captions": None}
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=[],
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            side_effect=fake_fetch,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        body = resp.get_json()
        assert body["refreshed"] == []
        # An unreadable page keeps its current tags — never emptied.
        assert db.get_campaign("unreadable")["content_types"] == ["Trucktok"]

    def test_unchanged_content_types_skip_quietly(self, client, db):
        db.save_campaign("b_two", {"title": "B - Two", "content_types": ["Trucktok"]})
        entries = [
            {
                "notion_page_id": "page-2", "title": "B - Two", "slug": "b_two",
                "artist": "B", "song": "Two", "official_sound": "", "sound_id": "",
                "start_date": "", "budget": 0, "content_types": ["Trucktok"],
            },
        ]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        body = resp.get_json()
        assert body["refreshed"] == []
        assert {s["slug"] for s in body["skipped"]} == {"b_two"}

    def test_new_campaign_carries_the_crm_captions(self, client, db):
        entries = [
            {
                "notion_page_id": "page-1", "title": "A - One", "slug": "a_one",
                "artist": "A", "song": "One", "official_sound": "", "sound_id": "",
                "start_date": "", "budget": 0, "content_types": [],
                "internal_captions": "pov: u miss him\nstill not over it",
            },
        ]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value=None,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert {c["slug"] for c in resp.get_json()["created"]} == {"a_one"}
        assert db.get_campaign("a_one")["internal_captions"] == "pov: u miss him\nstill not over it"

    def test_backfill_refreshes_captions_by_page_id_and_keeps_them_when_unreadable(self, client, db):
        db.save_campaign("changed", {
            "title": "C", "notion_page_id": "page-changed", "content_types": ["Coffee"],
            "internal_captions": "old line",
        })
        db.save_campaign("unreadable", {
            "title": "U", "notion_page_id": "page-unreadable", "content_types": ["Coffee"],
            "internal_captions": "kept line",
        })
        def fake_fetch(page_id):
            if page_id == "page-changed":
                return {"content_types": ["Coffee"], "internal_captions": "new line"}
            # The page reads, but its captions property does not.
            return {"content_types": ["Coffee"], "internal_captions": None}
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=[],
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            side_effect=fake_fetch,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.get_json()["refreshed"] == [{"slug": "changed", "internal_captions": "new line"}]
        assert db.get_campaign("changed")["internal_captions"] == "new line"
        assert db.get_campaign("unreadable")["internal_captions"] == "kept line"

    def test_same_titled_crm_row_never_overwrites_another_campaigns_captions(self, client, db):
        # Round 2 of a song slugs the same as round 1. The stored campaign
        # follows ITS CRM row, not whichever row shares its title.
        db.save_campaign("b_two", {
            "title": "B - Two", "notion_page_id": "page-round-1", "content_types": ["Coffee"],
            "internal_captions": "round one line",
        })
        entries = [
            {
                "notion_page_id": "page-round-2", "title": "B - Two", "slug": "b_two",
                "artist": "B", "song": "Two", "official_sound": "", "sound_id": "",
                "start_date": "", "budget": 0, "content_types": [],
                "internal_captions": "round two line",
            },
        ]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value=None,
        ):
            client.post("/api/webhooks/notion/sync")
        assert db.get_campaign("b_two")["internal_captions"] == "round one line"
        assert db.get_campaign("b_two")["content_types"] == ["Coffee"]


class TestScheduledNotionSync:
    @pytest.fixture(autouse=True)
    def configure_crm(self, monkeypatch):
        monkeypatch.setenv("NOTION_API_KEY", "test-only")
        monkeypatch.setattr(notion_crm_sync, "_refresh_after", "")

    def test_tick_creates_campaign_and_refreshes_existing_without_request(self, db):
        db.save_campaign("old", {
            "title": "Old", "notion_page_id": "page-old", "budget": 123,
            "content_types": ["Coffee"], "internal_captions": "old line",
        })
        db.save_creators("old", [{"username": "booked", "total_rate": 50}])
        entry = {
            "notion_page_id": "page-new", "title": "Artist - Song", "slug": "artist_song",
            "artist": "Artist", "song": "Song", "official_sound": "",
            "sound_id": "1234567890123456789", "start_date": "", "budget": 500,
            "content_types": ["POV"], "internal_captions": "first\nsecond",
        }

        def fetch(page_id):
            if page_id == "page-old":
                return {"content_types": ["Trucktok"], "internal_captions": "new line"}
            return None

        with patch.object(notion, "query_new_clients", return_value=[entry]), patch.object(
            notion, "fetch_page_campaign_fields", side_effect=fetch,
        ):
            notion_crm_sync.run_notion_crm_sync()
            assert db.get_campaign("artist_song")["content_types"] == ["POV"]
            assert db.get_campaign("artist_song")["internal_captions"] == "first\nsecond"
            assert db.get_campaign("old")["content_types"] == ["Trucktok"]
            assert db.get_campaign("old")["internal_captions"] == "new line"

            # A subsequent poll sees the same entry, but must preserve Hub data.
            db.save_creators("artist_song", [{"username": "new_booking", "total_rate": 25}])
            db.update_campaign_fields("artist_song", {"budget": 789})
            entry["content_types"] = None
            entry["internal_captions"] = None
            notion_crm_sync.run_notion_crm_sync()
            assert db.get_campaign("artist_song")["budget"] == 789
            assert db.get_campaign("artist_song")["content_types"] == ["POV"]
            assert db.get_campaign("artist_song")["internal_captions"] == "first\nsecond"
            assert [c["username"] for c in db.get_creators("artist_song")] == ["new_booking"]

        assert db.get_campaign("old")["budget"] == 123
        assert [c["username"] for c in db.get_creators("old")] == ["booked"]
        assert len(db.list_campaigns()) == 2
        assert {row["slug"] for row in db.list_campaign_captions()} == {"artist_song", "old"}

    def test_tick_rotates_linked_page_refresh_including_failures(self, db, monkeypatch, client):
        monkeypatch.setattr(notion_crm_sync, "_REFRESH_BATCH_SIZE", 1)
        for slug in ("a", "b", "c"):
            db.save_campaign(slug, {"title": slug, "notion_page_id": f"page-{slug}"})
        with patch.object(notion, "query_new_clients", return_value=[]) as query, patch.object(
            notion, "fetch_page_campaign_fields", return_value=None,
        ) as fetch:
            for _ in range(4):
                notion_crm_sync.run_notion_crm_sync()
            assert query.call_count == 4
            assert [call.args[0] for call in fetch.call_args_list] == [
                "page-a", "page-b", "page-c", "page-a",
            ]
            fetch.reset_mock()
            assert client.post("/api/webhooks/notion/sync").status_code == 200
            assert [call.args[0] for call in fetch.call_args_list] == [
                "page-a", "page-b", "page-c",
            ]

    def test_tick_does_not_start_more_page_reads_after_budget(self, db):
        db.save_campaign("old", {"title": "Old", "notion_page_id": "page-old"})
        with patch.object(notion, "query_new_clients", return_value=[]), patch.object(
            notion, "fetch_page_campaign_fields",
        ) as fetch, patch.object(notion_crm_sync, "time") as clock:
            clock.monotonic.side_effect = [100, 131]
            notion_crm_sync.run_notion_crm_sync()
        fetch.assert_not_called()

    def test_create_only_refuses_racing_slug_or_already_linked_page(self, db):
        db.save_campaign("existing", {
            "title": "Existing", "notion_page_id": "page-existing", "budget": 456,
        })
        db.save_creators("existing", [{"username": "already_booked"}])
        assert db.save_campaign("existing", {"title": "Replacement"}, create_only=True) == "conflict"
        assert db.save_campaign("new_slug", {
            "title": "Renamed", "notion_page_id": "page-existing",
        }, create_only=True) == "conflict"
        assert db.get_campaign("existing")["budget"] == 456
        assert [c["username"] for c in db.get_creators("existing")] == ["already_booked"]
        assert db.get_campaign("new_slug") is None

    def test_tick_cannot_overwrite_campaign_created_since_existence_check(self, db):
        db.save_campaign("racing", {"title": "Staff title", "budget": 456})
        db.save_creators("racing", [{"username": "already_booked"}])
        entry = {
            "notion_page_id": "page-racing", "title": "CRM title", "slug": "racing",
            "artist": "Artist", "song": "Song", "official_sound": "",
            "sound_id": "", "start_date": "", "budget": 0,
        }
        with patch.object(db, "campaign_exists", return_value=False), patch.object(
            notion, "query_new_clients", return_value=[entry],
        ):
            notion_crm_sync.run_notion_crm_sync()
        assert db.get_campaign("racing")["title"] == "Staff title"
        assert db.get_campaign("racing")["budget"] == 456
        assert [c["username"] for c in db.get_creators("racing")] == ["already_booked"]

    @pytest.mark.parametrize("url", ["/api/webhooks/notion", "/api/campaign/create"])
    def test_create_request_cannot_overwrite_campaign_imported_since_existence_check(
        self, client, db, url,
    ):
        db.save_campaign("racing", {"title": "Imported title", "budget": 456})
        db.save_creators("racing", [{"username": "already_booked"}])
        with patch.object(db, "campaign_exists", return_value=False):
            response = client.post(url, json={"title": "Racing"}, headers=_NOTION_HEADER)
        assert response.status_code == 409
        assert db.get_campaign("racing")["title"] == "Imported title"
        assert db.get_campaign("racing")["budget"] == 456
        assert [c["username"] for c in db.get_creators("racing")] == ["already_booked"]

    def test_tick_skips_without_credentials(self, db, monkeypatch):
        monkeypatch.delenv("NOTION_API_KEY")
        with patch.object(notion, "query_new_clients") as query:
            notion_crm_sync.run_notion_crm_sync()
        query.assert_not_called()


class TestSlackSoundsHook:
    def test_returns_500_without_channel_configured(self, client, monkeypatch):
        monkeypatch.delenv("SLACK_SOUNDS_CHANNEL", raising=False)
        resp = client.post("/api/webhooks/slack/sounds")
        assert resp.status_code == 500
