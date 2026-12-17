"""Guards for FAILURES #24 (no-op DDL at boot) and #26 (finished campaigns never scraped)."""
from types import SimpleNamespace

from campaign_manager import db


class _Catalog:
    """A session whose catalog has some columns, defaults and indexes."""

    def __init__(self, columns, defaults=None, indexes=()):
        self.columns, self.defaults, self.indexes = set(columns), defaults or {}, set(indexes)
        self.ddl = []

    def execute(self, statement, params=None):
        sql = str(statement)
        params = params or {}
        if "information_schema.columns" in sql and "column_default" in sql:
            value = self.defaults.get((params["t"], params["c"]))
            return SimpleNamespace(scalar=lambda: value)
        if "information_schema.columns" in sql:
            hit = (params["t"], params["c"]) in self.columns
            return SimpleNamespace(first=lambda: (1,) if hit else None)
        if "pg_indexes" in sql:
            hit = params["i"] in self.indexes
            return SimpleNamespace(first=lambda: (1,) if hit else None)
        self.ddl.append(sql)
        return SimpleNamespace()


def test_boot_runs_no_ddl_when_the_schema_is_already_right():
    s = _Catalog({("campaigns", "end_date")}, {("campaigns", "end_date_auto"): "false"}, {"ix_tok"})
    ran = db._run_schema_statements(s, (
        "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS end_date VARCHAR(20) DEFAULT ''",
        "ALTER TABLE campaigns ALTER COLUMN end_date_auto SET DEFAULT FALSE",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_tok ON creator_profiles (payout_token)",
    ))
    assert ran == 0
    assert s.ddl == ["SET LOCAL lock_timeout = '5s'"]


def test_boot_still_adds_what_is_missing():
    s = _Catalog(set(), {("campaigns", "attribution_overrides"): None})
    ran = db._run_schema_statements(s, (
        "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS end_date VARCHAR(20) DEFAULT ''",
        "ALTER TABLE campaigns ALTER COLUMN attribution_overrides SET DEFAULT '{}'::jsonb",
        "UPDATE campaigns SET end_date_auto = FALSE WHERE end_date_auto IS NULL",
    ))
    assert ran == 3 and len(s.ddl) == 4


def test_finished_campaigns_never_reach_the_scrape_roster(monkeypatch):
    from campaign_manager.services import scheduler

    campaigns = [{"slug": "done", "completion_status": "completed"},
                 {"slug": "live", "completion_status": "booked"},
                 {"slug": "fresh", "completion_status": "none"}]
    asked = []
    monkeypatch.setattr(scheduler._db, "list_campaigns", lambda **_kw: campaigns)
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: asked.append(slug) or [])
    refreshed = []
    monkeypatch.setattr(scheduler, "_refresh_single_campaign",
                        lambda slug, meta, **_kw: refreshed.append(slug) or {})
    monkeypatch.setattr(scheduler._db, "finish_cron_log", lambda *a: None)
    monkeypatch.setattr(scheduler._db, "get_cron_log_by_id", lambda _id: None)
    for name in ("_post_campaign_refresh_slack", "_post_new_matches_digest_slack"):
        monkeypatch.setattr(scheduler, name, lambda *_a: None)
    monkeypatch.setattr(scheduler, "_post_active_sounds_slack", lambda: None)
    monkeypatch.setattr(
        "campaign_manager.services.tides_tracker.auto_track_submitted_videos",
        lambda **_kw: SimpleNamespace(trackers_polled=0, trackers_failed=0,
                                      submission_ids_found=0, queue_rows_auto_tracked=0),
    )
    scheduler._run_campaign_refresh(None, None, SimpleNamespace(assert_held=lambda: None), 7)
    assert "done" not in asked and "done" not in refreshed
    assert set(refreshed) == {"live", "fresh"}
