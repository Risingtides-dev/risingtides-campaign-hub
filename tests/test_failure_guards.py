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


def _scrape_script(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "pi_scrape_under_test", Path(__file__).resolve().parents[1] / "scripts" / "pi_active_campaigns_scrape.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "LOCK_PATH", tmp_path / "lock")
    monkeypatch.setattr(mod, "boot_id", lambda: "boot-now")
    return mod


def test_a_long_live_run_keeps_its_lock_however_old(tmp_path, monkeypatch):
    import os
    mod = _scrape_script(tmp_path, monkeypatch)
    mod.LOCK_PATH.write_text(f"{os.getpid()} boot-now")
    os.utime(mod.LOCK_PATH, (1, 1))  # written long ago
    monkeypatch.setattr(mod, "pid_is_this_scraper", lambda pid: True)
    assert mod.clear_stale_lock() is False and mod.LOCK_PATH.exists()


def test_lock_of_a_dead_reused_or_previous_boot_owner_is_cleared(tmp_path, monkeypatch):
    import os
    mod = _scrape_script(tmp_path, monkeypatch)
    for text, owner in (("999999 boot-now", True), (f"{os.getpid()} boot-old", True),
                        (f"{os.getpid()} boot-now", False)):
        mod.LOCK_PATH.write_text(text)
        monkeypatch.setattr(mod, "pid_is_this_scraper", lambda pid, o=owner: o)
        assert mod.clear_stale_lock() is True and not mod.LOCK_PATH.exists()


def test_new_lock_records_pid_and_boot(tmp_path, monkeypatch):
    import os
    mod = _scrape_script(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "OUTPUT_ROOT", tmp_path)
    fd = mod.acquire_lock()
    try:
        assert mod.LOCK_PATH.read_text() == f"{os.getpid()} boot-now"
    finally:
        mod.release_lock(fd)


def test_a_briefly_refused_database_is_waited_out(tmp_path, monkeypatch):
    mod = _scrape_script(tmp_path, monkeypatch)
    tries, naps = [], []

    def connect():
        tries.append(1)
        if len(tries) < 3:
            raise OSError("Connection refused")

    out = mod.wait_for_database("postgresql://x", waits=(1, 2, 3), sleep=naps.append, connect=connect)
    assert out == {"ok": True, "attempts": 3, "errors": ["OSError", "OSError"]} and naps == [1, 2]
    down = mod.wait_for_database("postgresql://x", waits=(1,), sleep=naps.append,
                                 connect=lambda: (_ for _ in ()).throw(OSError("down")))
    assert down["ok"] is False and down["attempts"] == 2


def test_a_failed_link_handoff_is_retried(tmp_path, monkeypatch):
    mod = _scrape_script(tmp_path, monkeypatch)
    results = iter([{"ok": False, "returncode": 77}, {"ok": True, "returncode": 0}])
    out = mod.export_queue_with_retry(waits=(5, 5), sleep=lambda _s: None, export=lambda: next(results))
    assert out["ok"] is True and out["attempts"] == 2


def test_schema_probe_names_what_the_database_lacks(monkeypatch):
    from sqlalchemy import create_engine, text
    engine = create_engine("sqlite://")
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    assert db.schema_drift() == {}
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE account_identities"))
        conn.execute(text("ALTER TABLE campaigns RENAME TO campaigns_old"))
        conn.execute(text("CREATE TABLE campaigns (id INTEGER PRIMARY KEY, slug TEXT)"))
    drift = db.schema_drift()
    assert drift["account_identities"] == ["<table>"]
    assert "completion_status" in drift["campaigns"] and "slug" not in drift["campaigns"]
