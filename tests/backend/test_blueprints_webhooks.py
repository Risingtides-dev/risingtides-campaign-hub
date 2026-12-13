"""Integration tests for the /api/webhooks endpoints."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from campaign_manager.services import notion, notion_crm_sync
from campaign_manager.blueprints import webhooks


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
        # Seed an existing campaign (keyed by page id) so we exercise the skip path too.
        db.save_campaign("b_two", {"title": "B - Two", "artist": "B", "notion_page_id": "page-2"})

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
            "label": "Operator Edited Label", "notion_page_id": "page-2",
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
        db.save_campaign("b_two", {"title": "B - Two", "content_types": ["Trucktok"], "notion_page_id": "page-2"})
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
        monkeypatch.setattr(webhooks, "_crm_followup_cursor", "")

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
        monkeypatch.setattr(webhooks, "_CRM_FOLLOWUP_BATCH", 1)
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
        ) as fetch, patch.object(webhooks, "_crm_clock", side_effect=[100, 131]):
            notion_crm_sync.run_notion_crm_sync()
        fetch.assert_not_called()

    def test_create_only_refuses_racing_slug_or_already_linked_page(self, db):
        db.save_campaign("existing", {
            "title": "Existing", "notion_page_id": "page-existing", "budget": 456,
        })
        db.save_creators("existing", [{"username": "already_booked"}])
        assert db.save_campaign("existing", {"title": "Replacement"}, create_only=True) == "exists"
        assert db.save_campaign("new_slug", {
            "title": "Renamed", "notion_page_id": "page-existing",
        }, create_only=True) == "linked"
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

    @pytest.mark.parametrize("api_key", [None, "", " \t "])
    def test_tick_skips_without_credentials(self, db, monkeypatch, api_key):
        if api_key is None:
            monkeypatch.delenv("NOTION_API_KEY")
        else:
            monkeypatch.setenv("NOTION_API_KEY", api_key)
        with patch.object(notion, "query_new_clients") as query:
            notion_crm_sync.run_notion_crm_sync()
        query.assert_not_called()

    def test_service_tick_preserves_unlinked_campaign_fields(self, db):
        db.save_campaign("new_track", {
            "title": "Staff title", "budget": 900, "content_types": ["Keep"],
            "internal_captions": "staff copy",
        })
        with patch.object(notion, "query_new_clients", return_value=[_crm_entry()]):
            result = notion_crm_sync.sync_crm_campaigns(scheduled=True)
        assert result["ok"] is True
        assert result["created"] == result["refreshed"] == []
        meta = db.get_campaign("new_track")
        assert meta["content_types"] == ["Keep"]
        assert meta["internal_captions"] == "staff copy"
        assert meta["budget"] == 900
        assert not meta["notion_page_id"]

    def test_service_tick_recovers_after_failed_query_without_logging_content(self, db, caplog):
        with patch.object(notion, "query_new_clients", side_effect=[
            RuntimeError("private CRM content"), [_crm_entry()],
        ]), patch.object(notion, "fetch_page_campaign_fields", return_value=None):
            notion_crm_sync.run_notion_crm_sync()
            assert db.get_campaign("new_track") is None
            notion_crm_sync.run_notion_crm_sync()
        assert db.get_campaign("new_track") is not None
        assert "RuntimeError" in caplog.text
        assert "private CRM content" not in caplog.text

    def test_same_slug_row_never_refreshes_niches_and_unreadable_niches_are_kept(self, client, db):
        db.save_campaign("b_two", {"title": "B - Two", "notion_page_id": "page-1",
                                   "content_types": ["Keep"], "budget": 500})
        db.save_creators("b_two", [{"username": "booked", "total_rate": 50}])
        base = {"title": "B - Two", "slug": "b_two", "artist": "B", "song": "Two",
                "official_sound": "", "sound_id": "", "start_date": "", "budget": 0}
        entries = [{**base, "notion_page_id": "page-2", "content_types": ["Other"],
                    "internal_captions": "other"},
                   {**base, "notion_page_id": "page-1", "content_types": None}]
        with patch("campaign_manager.services.notion.query_new_clients", return_value=entries), \
                patch("campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None):
            body = client.post("/api/webhooks/notion/sync").get_json()
        meta = db.get_campaign("b_two")
        # page-2 is a different booking of the same title: its own round
        # campaign, while the linked b_two keeps its niches and bookings.
        assert body["refreshed"] == []
        assert [c["slug"] for c in body["created"]] == ["b_two_round_2"]
        assert db.get_campaign("b_two_round_2")["notion_page_id"] == "page-2"
        assert meta["content_types"] == ["Keep"] and meta["budget"] == 500
        assert [c["username"] for c in db.get_creators("b_two")] == ["booked"]

    def test_already_linked_crm_row_and_racing_create_are_skipped(self, client, db, monkeypatch):
        db.save_campaign("old_title", {"title": "Old Title", "notion_page_id": "page-1"})
        base = {"artist": "B", "song": "Two", "official_sound": "", "sound_id": "",
                "start_date": "", "budget": 0, "content_types": []}
        entries = [{**base, "notion_page_id": "page-1", "title": "New Title", "slug": "new_title"},
                   {**base, "notion_page_id": "page-9", "title": "Raced", "slug": "raced"}]
        db.save_campaign("raced", {"title": "Raced", "budget": 700})
        db.save_creators("raced", [{"username": "booked"}])
        real_exists = db.campaign_exists
        monkeypatch.setattr(db, "campaign_exists", lambda slug: slug != "raced" and real_exists(slug))
        with patch("campaign_manager.services.notion.query_new_clients", return_value=entries), \
                patch("campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None):
            body = client.post("/api/webhooks/notion/sync").get_json()
        assert body["created"] == []
        assert {(s["slug"], s["reason"]) for s in body["skipped"]} == {
            ("new_title", "CRM row already linked"), ("raced", "already exists")}
        assert db.get_campaign("new_title") is None
        assert db.get_campaign("raced")["budget"] == 700
        assert [c["username"] for c in db.get_creators("raced")] == ["booked"]

    def test_webhook_racing_create_returns_409_and_keeps_bookings(self, client, db, monkeypatch):
        db.save_campaign("x_y", {"title": "X - Y", "budget": 300})
        db.save_creators("x_y", [{"username": "booked"}])
        monkeypatch.setattr(db, "campaign_exists", lambda slug: False)
        resp = client.post("/api/webhooks/notion", json={"artist": "X", "song": "Y", "budget": 9},
                           headers=_NOTION_HEADER)
        assert resp.status_code == 409
        assert db.get_campaign("x_y")["budget"] == 300
        assert [c["username"] for c in db.get_creators("x_y")] == ["booked"]

    def test_different_page_id_does_not_overwrite_content_types(self, client, db):
        """A same-slug entry from a different CRM row must not refresh content_types."""
        db.save_campaign("b_two", {
            "title": "B - Two", "notion_page_id": "page-original",
            "content_types": ["POV"],
        })
        entries = [{
            "notion_page_id": "page-other", "title": "B - Two", "slug": "b_two",
            "artist": "B", "song": "Two", "official_sound": "", "sound_id": "",
            "start_date": "", "budget": 0, "content_types": ["Trucktok"],
            "internal_captions": None,
        }]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value=None,
        ):
            client.post("/api/webhooks/notion/sync")
        assert db.get_campaign("b_two")["content_types"] == ["POV"]

    def test_unreadable_content_types_none_not_applied(self, client, db):
        """content_types=None from CRM (unreadable) must not overwrite existing value."""
        db.save_campaign("b_two", {
            "title": "B - Two", "notion_page_id": "page-x", "content_types": ["POV"],
        })
        entries = [{
            "notion_page_id": "page-x", "title": "B - Two", "slug": "b_two",
            "artist": "B", "song": "Two", "official_sound": "", "sound_id": "",
            "start_date": "", "budget": 0, "content_types": None,
        }]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value=None,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        assert db.get_campaign("b_two")["content_types"] == ["POV"]

    def test_already_linked_page_id_is_skipped_not_created(self, client, db):
        """A new slug but the same notion_page_id as an existing campaign is skipped."""
        db.save_campaign("existing_slug", {"title": "Existing", "notion_page_id": "page-linked"})
        entries = [{
            "notion_page_id": "page-linked", "title": "New Title", "slug": "new_slug",
            "artist": "New", "song": "Track", "official_sound": "", "sound_id": "",
            "start_date": "", "budget": 0,
        }]
        with patch(
            "campaign_manager.services.notion.query_new_clients",
            return_value=entries,
        ), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            return_value=None,
        ):
            resp = client.post("/api/webhooks/notion/sync")
        body = resp.get_json()
        assert body["created"] == []
        assert any(s["slug"] == "new_slug" for s in body["skipped"])
        assert not db.campaign_exists("new_slug")

    def test_notion_webhook_already_linked_page_id_returns_409(self, client, db):
        """POST /api/webhooks/notion with a notion_page_id already in use returns 409."""
        db.save_campaign("existing_slug", {"title": "Existing", "notion_page_id": "page-taken"})
        resp = client.post(
            "/api/webhooks/notion",
            json={"artist": "New", "song": "Track", "notion_page_id": "page-taken"},
            headers=_NOTION_HEADER,
        )
        assert resp.status_code == 409
        assert resp.get_json()["code"] == "linked"
        assert not db.campaign_exists("new_track")


class TestSlackSoundsHook:
    def test_returns_500_without_channel_configured(self, client, monkeypatch):
        monkeypatch.delenv("SLACK_SOUNDS_CHANNEL", raising=False)
        resp = client.post("/api/webhooks/slack/sounds")
        assert resp.status_code == 500


def _crm_entry(page_id="page-new", slug="new_track", **extra):
    return {
        "notion_page_id": page_id, "title": "New - Track", "slug": slug, "artist": "New",
        "song": "Track", "official_sound": "", "sound_id": "", "start_date": "",
        "budget": 750, "content_types": ["Trucktok"], "internal_captions": "line one",
        **extra,
    }


class TestScheduledCrmSync:
    @pytest.fixture(autouse=True)
    def _reset_rotation(self, monkeypatch):
        from campaign_manager.blueprints import webhooks
        monkeypatch.setattr(webhooks, "_crm_followup_cursor", "")

    def _seed_links(self, db, count):
        for i in range(count):
            db.save_campaign(f"c{i:02d}", {"title": f"C{i}", "notion_page_id": f"page-{i:02d}"})

    def test_request_free_tick_creates_campaign_visible_to_posting(self, db, monkeypatch):
        from campaign_manager.services import scheduler
        monkeypatch.setenv("NOTION_API_KEY", "test-key")
        with patch("campaign_manager.services.notion.query_new_clients", return_value=[_crm_entry()]), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
        ):
            scheduler.run_notion_crm_sync()
        meta = db.get_campaign("new_track")
        assert meta["budget"] == 750
        assert meta["content_types"] == ["Trucktok"]
        assert [c["slug"] for c in db.list_campaign_captions()] == ["new_track"]

    def test_repeat_poll_preserves_budget_and_creators(self, db):
        from campaign_manager.blueprints.webhooks import sync_crm_campaigns
        with patch("campaign_manager.services.notion.query_new_clients", return_value=[_crm_entry()]), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
        ):
            sync_crm_campaigns(scheduled=True)
            db.update_campaign_fields("new_track", {"budget": 900})
            db.save_creators("new_track", [{"username": "someone", "rate": 50, "posts_owed": 1}])
            result = sync_crm_campaigns(scheduled=True)
        assert result["created"] == []
        assert db.get_campaign("new_track")["budget"] == 900
        assert [c["username"] for c in db.get_creators("new_track")] == ["someone"]

    def test_skips_without_credentials_or_storage(self, monkeypatch):
        from campaign_manager import db as _db
        from campaign_manager.services import scheduler
        monkeypatch.delenv("NOTION_API_KEY", raising=False)
        with patch("campaign_manager.blueprints.webhooks.sync_crm_campaigns") as sync:
            scheduler.run_notion_crm_sync()
            monkeypatch.setenv("NOTION_API_KEY", "test-key")
            monkeypatch.setattr(_db, "is_active", lambda: False)
            scheduler.run_notion_crm_sync()
        sync.assert_not_called()

    def test_rotation_advances_through_failures_and_wraps(self, db):
        from campaign_manager.blueprints.webhooks import sync_crm_campaigns
        self._seed_links(db, 45)
        reads = []

        def fake_fetch(page_id):
            reads.append(page_id)
            return None  # every page unreadable: the cursor still advances

        with patch("campaign_manager.services.notion.query_new_clients", return_value=[]), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", side_effect=fake_fetch,
        ):
            for _ in range(3):
                sync_crm_campaigns(scheduled=True)
        ids = [f"page-{i:02d}" for i in range(45)]
        assert reads == ids[:20] + ids[20:40] + ids[40:] + ids[:15]

    def test_time_budget_stops_new_reads(self, db, monkeypatch):
        from campaign_manager.blueprints import webhooks
        self._seed_links(db, 10)
        now = [0.0]
        monkeypatch.setattr(webhooks, "_crm_clock", lambda: now[0])
        reads = []

        def slow_fetch(page_id):
            reads.append(page_id)
            now[0] += 10  # three reads exhaust the 30-second budget
            return None

        with patch("campaign_manager.services.notion.query_new_clients", return_value=[]), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields", side_effect=slow_fetch,
        ):
            webhooks.sync_crm_campaigns(scheduled=True)
            assert reads == ["page-00", "page-01", "page-02"]
            webhooks.sync_crm_campaigns(scheduled=True)
        assert reads[3:6] == ["page-03", "page-04", "page-05"]

    def test_manual_sync_walks_the_whole_roster(self, client, db):
        self._seed_links(db, 45)
        reads = []
        with patch("campaign_manager.services.notion.query_new_clients", return_value=[]), patch(
            "campaign_manager.services.notion.fetch_page_campaign_fields",
            side_effect=lambda page_id: reads.append(page_id),
        ):
            resp = client.post("/api/webhooks/notion/sync")
        assert resp.status_code == 200
        assert len(reads) == 45
