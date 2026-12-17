"""Tests for campaign_manager.db CRUD helpers using the in-memory DB."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace


# Helper used by several tests.
def _make_campaign(db, slug="my_campaign", title="My Campaign", **extra):
    meta = {
        "title": title,
        "slug": slug,
        "artist": "Artist",
        "song": "Song",
        "official_sound": "https://tiktok.com/music/X-1234567890",
        "sound_id": "1234567890",
        "start_date": "2026-04-01",
        "budget": 1000.0,
        "platform": "tiktok",
        **extra,
    }
    db.save_campaign(slug, meta)
    return meta


class TestCampaignCrud:
    def test_init_runs_chartmetric_column_self_heal(self, monkeypatch):
        from campaign_manager import db as db_module
        monkeypatch.setattr(db_module, "_engine", db_module._engine)
        monkeypatch.setattr(db_module, "_SessionLocal", db_module._SessionLocal)
        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def execute(self, *_): pass
            def commit(self): pass
        monkeypatch.setattr(db_module, "create_engine", lambda *a, **k: object())
        monkeypatch.setattr(db_module, "sessionmaker", lambda **k: Session)
        monkeypatch.setattr(db_module.Base.metadata, "create_all", lambda *_: None)
        monkeypatch.setattr(db_module, "_sync_columns", lambda: None)
        monkeypatch.setattr(db_module, "_self_heal_completion_status", lambda: True)
        healed = []
        monkeypatch.setattr(db_module, "_self_heal_chartmetric_columns", lambda: healed.append(True))
        assert db_module.init("postgresql://example.invalid/campaigns") is True
        assert healed == [True]

    def test_save_and_fetch_campaign(self, db):
        _make_campaign(db)
        meta = db.get_campaign("my_campaign")
        assert meta is not None
        assert meta["title"] == "My Campaign"
        assert meta["artist"] == "Artist"
        assert meta["budget"] == 1000.0

    def test_create_only_refuses_existing_slug_linked_page_and_duplicate_sound(self, db):
        _make_campaign(db, notion_page_id="page-1")
        db.save_creators("my_campaign", [{"username": "booked"}])
        assert db.save_campaign("my_campaign", {"title": "X", "budget": 1}, create_only=True) == "exists"
        assert db.save_campaign("other", {"title": "O", "notion_page_id": "page-1"},
                                create_only=True) == "linked"
        assert db.save_campaign("dupe", {"title": "D", "official_sound": "https://tiktok.com/music/X-1234567890"},
                                expected_official_sound="", create_only=True) == "duplicate"
        assert db.get_campaign("other") is None and db.get_campaign("dupe") is None
        assert db.get_campaign("my_campaign")["budget"] == 1000.0
        assert [c["username"] for c in db.get_creators("my_campaign")] == ["booked"]
        assert db.save_campaign("fresh", {"title": "F"}, create_only=True) is None
        assert db.save_campaign("my_campaign", {"title": "Updated"}) is None  # ordinary update

    def test_create_only_reports_competing_insert_as_exists(self, db, monkeypatch):
        from sqlalchemy.exc import IntegrityError
        real = db.get_session

        def racing_session():
            s = real()
            def commit():
                raise IntegrityError("INSERT", {}, Exception("unique slug"))
            s.commit = commit
            return s
        monkeypatch.setattr(db, "get_session", racing_session)
        assert db.save_campaign("raced", {"title": "R"}, create_only=True) == "exists"
        monkeypatch.setattr(db, "get_session", real)
        assert db.get_campaign("raced") is None

    def test_get_missing_campaign_returns_none(self, db):
        assert db.get_campaign("doesnotexist") is None

    def test_campaign_exists(self, db):
        _make_campaign(db)
        assert db.campaign_exists("my_campaign") is True
        assert db.campaign_exists("nope") is False

    def test_get_campaign_id(self, db):
        _make_campaign(db)
        assert isinstance(db.get_campaign_id("my_campaign"), int)
        assert db.get_campaign_id("missing") is None

    def test_save_campaign_is_upsert(self, db):
        _make_campaign(db, title="Original")
        _make_campaign(db, title="Updated")
        assert db.get_campaign("my_campaign")["title"] == "Updated"

    def test_partial_save_preserves_end_date_and_auto_flag(self, db):
        _make_campaign(db, end_date="2026-05-01", end_date_auto=True)
        db.save_campaign("my_campaign", {"title": "Updated"})
        saved = db.get_campaign("my_campaign")
        assert saved["end_date"] == "2026-05-01"
        assert saved["end_date_auto"] is True

    def test_update_campaign_fields(self, db):
        _make_campaign(db)
        db.update_campaign_fields("my_campaign", {"completion_status": "completed"})
        assert db.get_campaign("my_campaign")["completion_status"] == "completed"

    def test_chartmetric_self_heal_issues_end_date_auto_statements(self, monkeypatch):
        from campaign_manager import db as db_module
        executed = []
        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def execute(self, statement, params=None):
                # An empty catalog: every column, default and index is missing.
                executed.append(str(statement))
                return SimpleNamespace(first=lambda: None, scalar=lambda: None)
            def commit(self): pass
        monkeypatch.setattr(db_module, "_SessionLocal", lambda: Session())
        db_module._self_heal_chartmetric_columns()
        assert any("ADD COLUMN IF NOT EXISTS end_date_auto BOOLEAN DEFAULT FALSE" in sql for sql in executed)
        assert any("UPDATE campaigns SET end_date_auto = FALSE WHERE end_date_auto IS NULL" in sql for sql in executed)
        assert any("ALTER COLUMN end_date_auto SET DEFAULT FALSE" in sql for sql in executed)
        assert any("ADD COLUMN IF NOT EXISTS attribution_overrides JSONB DEFAULT '{}'::jsonb" in sql for sql in executed)
        assert any("UPDATE campaigns SET attribution_overrides = '{}'::jsonb WHERE attribution_overrides IS NULL" in sql for sql in executed)
        assert any("ALTER COLUMN attribution_overrides SET DEFAULT '{}'::jsonb" in sql for sql in executed)

    def test_update_campaign_stats(self, db):
        _make_campaign(db)
        db.update_campaign_stats("my_campaign", total_views=999, total_likes=10)
        meta = db.get_campaign("my_campaign")
        assert meta["stats"]["total_views"] == 999
        assert meta["stats"]["total_likes"] == 10
        assert meta["stats"]["last_scrape"]

    def test_list_campaigns_can_exclude_completed(self, db):
        _make_campaign(db, slug="a", completion_status="none")
        _make_campaign(db, slug="b", completion_status="completed")
        slugs = {c["slug"] for c in db.list_campaigns(exclude_completed=True)}
        assert slugs == {"a"}

    def test_empty_notion_id_normalized_to_null(self, db):
        """Avoid unique-constraint violations on multiple empty notion_page_ids."""
        _make_campaign(db, slug="a", notion_page_id="")
        _make_campaign(db, slug="b", notion_page_id="")
        # Both should coexist — the empty string was converted to NULL.
        assert db.campaign_exists("a")
        assert db.campaign_exists("b")

    def test_create_only_refuses_existing_slug(self, db):
        _make_campaign(db, slug="taken")
        result = db.save_campaign("taken", {"title": "New"}, create_only=True)
        assert result == "exists"
        # Original title untouched
        assert db.get_campaign("taken")["title"] == "My Campaign"

    def test_create_only_creates_when_slug_is_new(self, db):
        result = db.save_campaign("fresh", {"title": "Fresh"}, create_only=True)
        assert result is None
        assert db.campaign_exists("fresh")

    def test_create_only_refuses_already_linked_notion_page_id(self, db):
        _make_campaign(db, slug="linked", notion_page_id="page-abc")
        # Same page_id under a different slug
        result = db.save_campaign(
            "new_slug", {"title": "New", "notion_page_id": "page-abc"}, create_only=True,
        )
        assert result == "linked"
        assert not db.campaign_exists("new_slug")

    def test_create_only_allows_null_notion_page_id_on_multiple_campaigns(self, db):
        r1 = db.save_campaign("x", {"title": "X", "notion_page_id": ""}, create_only=True)
        r2 = db.save_campaign("y", {"title": "Y", "notion_page_id": ""}, create_only=True)
        assert r1 is None
        assert r2 is None

    def test_create_only_preserves_bookings_on_refused_slug(self, db):
        """create_only refuses without touching any existing data."""
        _make_campaign(db, slug="booked", budget=5000.0)
        db.save_campaign("booked", {"title": "Overwrite", "budget": 0}, create_only=True)
        assert db.get_campaign("booked")["budget"] == 5000.0


class TestCreatorCrud:
    def test_save_and_get_creators(self, db):
        _make_campaign(db)
        db.save_creators("my_campaign", [
            {"username": "alice", "posts_owed": 2, "total_rate": 500},
            {"username": "bob", "posts_owed": 1, "total_rate": 200, "paid": "yes"},
        ])
        creators = db.get_creators("my_campaign")
        assert len(creators) == 2
        by_name = {c["username"]: c for c in creators}
        assert by_name["alice"]["posts_owed"] == 2
        assert by_name["bob"]["paid"] == "yes"

    def test_save_creators_replaces_existing(self, db):
        _make_campaign(db)
        db.save_creators("my_campaign", [{"username": "alice"}])
        db.save_creators("my_campaign", [{"username": "bob"}])
        creators = db.get_creators("my_campaign")
        assert [c["username"] for c in creators] == ["bob"]

    def test_get_creators_for_missing_campaign(self, db):
        assert db.get_creators("missing") == []

    def test_save_creators_ignores_missing_campaign(self, db):
        # Should silently no-op — does not raise.
        db.save_creators("missing", [{"username": "x"}])


class TestPaypalMemory:
    def test_save_and_recall(self, db):
        db.save_paypal("alice", "alice@example.com")
        assert db.get_paypal("alice") == "alice@example.com"

    def test_lookup_is_case_insensitive(self, db):
        db.save_paypal("Alice", "alice@example.com")
        assert db.get_paypal("ALICE") == "alice@example.com"

    def test_missing_returns_empty(self, db):
        assert db.get_paypal("ghost") == ""

    def test_get_all_returns_full_map(self, db):
        db.save_paypal("a", "a@x")
        db.save_paypal("b", "b@x")
        assert db.get_all_paypal() == {"a": "a@x", "b": "b@x"}

    def test_save_ignores_empty(self, db):
        db.save_paypal("", "email@x")
        db.save_paypal("alice", "")
        assert db.get_all_paypal() == {}

    def test_save_updates_existing(self, db):
        db.save_paypal("alice", "a1@x")
        db.save_paypal("alice", "a2@x")
        assert db.get_paypal("alice") == "a2@x"


class TestInbox:
    def _item(self, **overrides):
        item = {
            "id": "abc-1",
            "created_at": datetime.now().isoformat(),
            "status": "pending",
            "source": "slack",
            "raw_message": "msg",
            "campaign_name": "n",
            "campaign_slug": "",
            "campaign_suggested": False,
            "creators": [],
            "notes": "",
        }
        item.update(overrides)
        return item

    def test_save_and_get_inbox(self, db):
        db.save_inbox_item(self._item(id="i1"))
        db.save_inbox_item(self._item(id="i2", status="approved"))
        all_items = db.get_inbox(status="all")
        assert {i["id"] for i in all_items} == {"i1", "i2"}

    def test_get_inbox_filters_by_status(self, db):
        db.save_inbox_item(self._item(id="i1", status="pending"))
        db.save_inbox_item(self._item(id="i2", status="approved"))
        assert [i["id"] for i in db.get_inbox(status="pending")] == ["i1"]
        assert [i["id"] for i in db.get_inbox(status="approved")] == ["i2"]

    def test_get_inbox_item_returns_dict(self, db):
        db.save_inbox_item(self._item(id="i1"))
        assert db.get_inbox_item("i1")["id"] == "i1"

    def test_get_missing_inbox_item(self, db):
        assert db.get_inbox_item("nope") is None

    def test_update_inbox_item(self, db):
        db.save_inbox_item(self._item(id="i1"))
        updated = db.update_inbox_item("i1", {"status": "approved"})
        assert updated is True
        assert db.get_inbox_item("i1")["status"] == "approved"

    def test_update_missing_returns_false(self, db):
        assert db.update_inbox_item("nope", {"status": "x"}) is False


class TestInternalCreators:
    def test_add_and_list(self, db):
        added = db.add_internal_creators(["alice", "@bob", "alice"])
        assert sorted(added) == ["@bob", "alice"] or sorted(added) == ["alice", "bob"]
        creators = db.get_internal_creators()
        assert "alice" in creators
        assert "bob" in creators or "@bob" not in creators

    def test_add_skips_duplicates(self, db):
        db.add_internal_creators(["alice"])
        added_second = db.add_internal_creators(["alice"])
        assert added_second == []

    def test_remove_internal_creator(self, db):
        db.add_internal_creators(["alice"])
        db.remove_internal_creator("alice")
        assert "alice" not in db.get_internal_creators()


class TestMatchedVideos:
    def test_replace_matched_videos_inserts_and_preserves_tracked_at(self, db):
        _make_campaign(db)
        # Initial scrape: two fresh URLs.
        db.replace_matched_videos("my_campaign", [
            {"url": "v1", "song": "S", "artist": "A", "views": 100},
            {"url": "v2", "song": "S", "artist": "A", "views": 50},
        ])
        videos = db.get_matched_videos("my_campaign")
        assert {v["url"] for v in videos} == {"v1", "v2"}

        # Manually mark v1 tracked via update (simulating human action).
        from campaign_manager.models import MatchedVideo
        with db.get_session() as s:
            s.query(MatchedVideo).filter_by(url="v1").update(
                {"tracked_at": datetime(2026, 1, 1)}
            )
            s.commit()

        # Second scrape: refresh stats. tracked_at must survive.
        db.replace_matched_videos("my_campaign", [
            {"url": "v1", "song": "S", "artist": "A", "views": 500},
        ])
        with db.get_session() as s:
            row = s.query(MatchedVideo).filter_by(url="v1").first()
            assert row.tracked_at == datetime(2026, 1, 1)
            assert row.views == 500

    def test_stored_counts_never_go_down(self, db):
        _make_campaign(db)
        db.replace_matched_videos("my_campaign", [{"url": "v1", "views": 900, "likes": 90}])
        # A rate-limited re-read returns zeros; a later read returns more.
        db.replace_matched_videos("my_campaign", [{"url": "v1", "views": 0, "likes": None}])
        assert db.get_matched_videos("my_campaign")[0]["views"] == 900
        db.replace_matched_videos("my_campaign", [{"url": "v1", "views": 950, "likes": 95}])
        row = db.get_matched_videos("my_campaign")[0]
        assert (row["views"], row["likes"]) == (950, 95)

    def test_save_matched_videos_dedupes(self, db):
        _make_campaign(db)
        db.save_matched_videos("my_campaign", [
            {"url": "v1"},
            {"url": "v1"},
            {"url": "v2"},
        ])
        videos = db.get_matched_videos("my_campaign")
        assert {v["url"] for v in videos} == {"v1", "v2"}


class TestSyncedNotionIds:
    def test_collects_non_empty_notion_ids(self, db):
        _make_campaign(db, slug="a", notion_page_id="notion-1")
        _make_campaign(db, slug="b", notion_page_id="notion-2")
        _make_campaign(db, slug="c")  # no notion id
        assert db.get_synced_notion_ids() == {"notion-1", "notion-2"}


class TestCronLog:
    def test_create_and_finish(self, db):
        log_id = db.create_cron_log("campaign_refresh")
        assert isinstance(log_id, int)
        db.finish_cron_log(log_id, status="completed", summary={"runs": 1})
        logs = db.get_cron_logs(limit=10)
        assert logs[0]["status"] == "completed"
        assert logs[0]["summary"] == {"runs": 1}

    def test_get_by_id(self, db):
        log_id = db.create_cron_log("internal_scrape")
        assert db.get_cron_log_by_id(log_id)["job_type"] == "internal_scrape"
        assert db.get_cron_log_by_id(99999) is None


    def test_queued_manual_request_transitions_once(self, db):
        log_id = db.create_cron_log("campaign_refresh", status="queued")
        assert db.get_cron_log_by_id(log_id)["status"] == "queued"
        assert db.transition_cron_log(log_id, "queued", "running")
        assert not db.transition_cron_log(log_id, "queued", "running")
        db.finish_cron_log(log_id, "completed", {"runs": 1})
        assert db.get_cron_log_by_id(log_id)["status"] == "completed"

    def test_bind_requires_queued_receipt_and_keeps_lease_identity(self, db):
        log_id = db.create_cron_log("campaign_refresh", status="queued")
        lease = db._ScrapeJobLease(backend_pid=17, backend_start="session-17")
        assert db.bind_cron_log_to_scrape_lease(log_id, "campaign_refresh", lease)
        from campaign_manager.models import CronLog
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            assert row.summary["_scrape_lock_owner"] == {
                "pid": 17, "backend_start": "session-17",
            }
        assert "_scrape_lock_owner" not in db.get_cron_log_by_id(log_id)["summary"]
        assert "_scrape_lock_owner" not in db.get_cron_logs()[0]["summary"]
        assert not db.bind_cron_log_to_scrape_lease(log_id, "internal_scrape", lease)
        assert db.transition_cron_log(log_id, "queued", "running")
        assert not db.bind_cron_log_to_scrape_lease(log_id, "campaign_refresh", lease)

    def test_janitor_reaps_orphaned_queued_request_without_restarting(self, db):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("campaign_refresh", status="queued")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            session.commit()
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [log_id]
        assert db.get_cron_log_by_id(log_id)["status"] == "failed"
        assert not db.transition_cron_log(log_id, "queued", "running")

    def test_janitor_marks_orphaned_dispatch_unknown(self, db):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("campaign_refresh", status="queued")
        assert db.transition_cron_log(log_id, "queued", "dispatching")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            session.commit()
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [log_id]
        receipt = db.get_cron_log_by_id(log_id)
        assert receipt["status"] == "unknown"
        assert "reconcile before retry" in receipt["summary"]["error"]
        assert not db.transition_cron_log(log_id, "dispatching", "delegated")

    def test_janitor_dispatching_unknown_despite_unrelated_hub_lock(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("campaign_refresh", status="queued")
        assert db.transition_cron_log(log_id, "queued", "dispatching")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner", lambda _job: {"pid": 9, "backend_start": "old"})
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [log_id]
        assert db.get_cron_log_by_id(log_id)["status"] == "unknown"

    def test_janitor_keeps_queued_capacity_waiter_with_live_job_lock(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("internal_scrape", status="queued")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner",
                            lambda job: {"pid": 9, "backend_start": "old"}
                            if job == "internal_scrape" else None)
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == []
        assert db.get_cron_log_by_id(log_id)["status"] == "queued"

    def test_janitor_keeps_running_job_with_live_database_lock(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("campaign_refresh")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner", lambda _job: {"pid": 9, "backend_start": "old"})
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == []
        assert db.get_cron_log_by_id(log_id)["status"] == "running"

    def test_janitor_reaps_old_receipt_while_newer_same_type_lock_is_held(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        old_id = db.create_cron_log("campaign_refresh", status="queued")
        current_id = db.create_cron_log("campaign_refresh", status="queued")
        old_owner = {"pid": 8, "backend_start": "old-session"}
        current_owner = {"pid": 9, "backend_start": "new-session"}
        with db.get_session() as session:
            old = session.query(CronLog).filter_by(id=old_id).one()
            current = session.query(CronLog).filter_by(id=current_id).one()
            old.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=2)
            current.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=1)
            old.summary = {"_scrape_lock_owner": old_owner}
            current.summary = {"_scrape_lock_owner": current_owner}
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner", lambda _job: current_owner)

        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [old_id]
        assert db.get_cron_log_by_id(old_id)["status"] == "failed"
        assert db.get_cron_log_by_id(current_id)["status"] == "queued"
        assert not db.transition_cron_log(old_id, "queued", "running")

    def test_janitor_reaps_legacy_orphan_when_new_bound_lock_is_held(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        old_id = db.create_cron_log("internal_scrape", status="running")
        current_id = db.create_cron_log("internal_scrape", status="queued")
        owner = {"pid": 9, "backend_start": "new-session"}
        with db.get_session() as session:
            old = session.query(CronLog).filter_by(id=old_id).one()
            current = session.query(CronLog).filter_by(id=current_id).one()
            old.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=2)
            current.summary = {"_scrape_lock_owner": owner}
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner", lambda _job: owner)

        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [old_id]
        assert db.get_cron_log_by_id(current_id)["status"] == "queued"

    def test_janitor_bounds_legacy_unbound_receipt_under_unrelated_lock(self, db, monkeypatch):
        from datetime import datetime, timedelta
        from campaign_manager.models import CronLog

        log_id = db.create_cron_log("campaign_refresh", status="running")
        with db.get_session() as session:
            row = session.query(CronLog).filter_by(id=log_id).one()
            row.started_at = datetime.now(db.EST).replace(tzinfo=None) - timedelta(hours=25)
            session.commit()
        monkeypatch.setattr(db, "scrape_job_lock_owner",
                            lambda _job: {"pid": 9, "backend_start": "unrelated"})
        assert db.reap_orphaned_cron_logs(threshold_minutes=30) == [log_id]
        assert db.get_cron_log_by_id(log_id)["status"] == "failed"


class TestNetworkCreators:
    def test_add_and_fetch(self, db):
        db.add_network_creator({"username": "alice", "default_rate": 100})
        creators = db.get_network_creators()
        assert len(creators) == 1
        assert creators[0]["username"] == "alice"

    def test_get_single(self, db):
        db.add_network_creator({"username": "alice"})
        assert db.get_network_creator("alice")["username"] == "alice"
        assert db.get_network_creator("ghost") is None

    def test_update(self, db):
        db.add_network_creator({"username": "alice", "default_rate": 100})
        db.update_network_creator("alice", {"default_rate": 500})
        assert db.get_network_creator("alice")["default_rate"] == 500

    def test_remove(self, db):
        db.add_network_creator({"username": "alice"})
        assert db.remove_network_creator("alice") is True
        assert db.get_network_creator("alice") is None
        assert db.remove_network_creator("alice") is False

    @staticmethod
    def _seed_underscore_roster(db):
        """a_b and acb differ only by an underscore, a SQL LIKE wildcard.

        ``add_network_creator`` lowercases on write, so A_C is stored as a_c.
        """
        db.add_network_creator({"username": "a_b", "default_rate": 10})
        db.add_network_creator({"username": "acb", "default_rate": 20})
        db.add_network_creator({"username": "A_C", "default_rate": 30})

    def test_get_matches_exact_handle_not_wildcard(self, db):
        self._seed_underscore_roster(db)
        assert db.get_network_creator("a_b")["default_rate"] == 10
        assert db.get_network_creator("acb")["default_rate"] == 20
        # Case-insensitive identity is preserved.
        assert db.get_network_creator("a_c")["default_rate"] == 30
        assert db.get_network_creator(" @A_C ")["default_rate"] == 30
        assert db.get_network_creator("ghost") is None
        # ``%`` and ``_`` are literal handle characters, never LIKE wildcards.
        assert db.get_network_creator("%") is None
        assert db.get_network_creator("a%") is None
        assert db.get_network_creator("a__") is None

    def test_update_matches_exact_handle_not_wildcard(self, db):
        self._seed_underscore_roster(db)
        updated = db.update_network_creator("a_b", {"default_rate": 500})
        assert updated["username"] == "a_b"
        assert db.get_network_creator("a_b")["default_rate"] == 500
        assert db.get_network_creator("acb")["default_rate"] == 20
        assert db.update_network_creator("A_C", {"default_rate": 600})["username"] == "a_c"
        # Wildcard input updates nothing.
        assert db.update_network_creator("%", {"default_rate": 999}) is None
        assert db.update_network_creator("a_b%", {"default_rate": 999}) is None
        assert sorted((c["username"], c["default_rate"]) for c in db.get_network_creators()) == [
            ("a_b", 500), ("a_c", 600), ("acb", 20),
        ]

    def test_remove_deletes_only_exact_handle(self, db):
        self._seed_underscore_roster(db)
        assert db.remove_network_creator("a_b") is True
        assert db.get_network_creator("a_b") is None
        assert db.get_network_creator("acb")["default_rate"] == 20
        assert db.remove_network_creator("A_C") is True
        assert db.get_network_creator("a_c") is None
        assert [c["username"] for c in db.get_network_creators()] == ["acb"]

    def test_remove_percent_cannot_delete_arbitrary_rows(self, db):
        self._seed_underscore_roster(db)
        assert db.remove_network_creator("%") is False
        assert db.remove_network_creator("a%") is False
        assert db.remove_network_creator("%a_b%") is False
        assert sorted(c["username"] for c in db.get_network_creators()) == ["a_b", "a_c", "acb"]


class TestListCampaignsWithCreatorsCompletionFilter:
    """The `completion` narrowing has to happen IN THE QUERY.

    The campaigns list endpoint's cost scales with what this function
    returns — every campaign costs a meta dict, a dict per creator, a
    dict per matched_video, a budget calc, and a stats resolution. Prod
    sits at ~285 completed vs ~37 active campaigns, with ~90% of all
    matched_videos hanging off the completed ones, so loading the lot
    and filtering in Python made the default page load do roughly 10x
    the work it needed to. These tests fail if someone drops the filter
    back into the caller.
    """

    def _two_campaigns(self, db):
        _make_campaign(db, slug="live_one", title="Live One")
        _make_campaign(db, slug="done_one", title="Done One",
                       completion_status="completed")
        db.save_creators("live_one", [{"username": "live_creator", "rate": 100}])
        db.save_creators("done_one", [{"username": "done_creator", "rate": 100}])
        db.save_matched_videos("live_one", [
            {"url": "https://tiktok.com/@live_creator/video/1", "account": "live_creator"},
        ])
        db.save_matched_videos("done_one", [
            {"url": "https://tiktok.com/@done_creator/video/2", "account": "done_creator"},
            {"url": "https://tiktok.com/@done_creator/video/3", "account": "done_creator"},
        ])

    def test_active_returns_only_live_campaigns(self, db):
        self._two_campaigns(db)
        rows = db.list_campaigns_with_creators(
            with_matched_videos=True, completion="active")
        assert [meta["slug"] for meta, _c, _mv in rows] == ["live_one"]

    def test_finished_returns_only_completed_campaigns(self, db):
        self._two_campaigns(db)
        rows = db.list_campaigns_with_creators(
            with_matched_videos=True, completion="finished")
        assert [meta["slug"] for meta, _c, _mv in rows] == ["done_one"]

    def test_default_still_returns_everything(self, db):
        self._two_campaigns(db)
        rows = db.list_campaigns_with_creators(with_matched_videos=True)
        assert sorted(meta["slug"] for meta, _c, _mv in rows) == ["done_one", "live_one"]

    def test_filter_also_narrows_the_child_fetches(self, db):
        """The point of filtering here rather than in the caller: the
        selectinload for creators/matched_videos is driven by the
        campaign IDs this query returns, so completed campaigns' rows
        are never pulled out of Postgres at all."""
        self._two_campaigns(db)
        rows = db.list_campaigns_with_creators(
            with_matched_videos=True, completion="active")
        assert sum(len(c) for _m, c, _mv in rows) == 1     # not 2
        assert sum(len(mv) for _m, _c, mv in rows) == 1    # not 3



def test_receipt_owner_moves_only_from_the_old_session(db):
    from campaign_manager.models import CronLog
    log_id = db.create_cron_log("campaign_refresh", status="running")
    old, new = {"pid": 1, "backend_start": "a"}, {"pid": 2, "backend_start": "b"}
    with db.get_session() as s:
        s.query(CronLog).filter_by(id=log_id).update({"summary": {"_scrape_lock_owner": old}})
        s.commit()
    db._rebind_cron_log_owner(log_id, "campaign_refresh", {"pid": 9, "backend_start": "z"}, new)
    with db.get_session() as s:
        assert s.get(CronLog, log_id).summary["_scrape_lock_owner"] == old  # not ours: untouched
    db._rebind_cron_log_owner(log_id, "campaign_refresh", old, new)
    with db.get_session() as s:
        assert s.get(CronLog, log_id).summary["_scrape_lock_owner"] == new
