"""FAILURES #4/#11: one run-status contract; a stale TikTok read starts a catch-up."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from campaign_manager.services import run_health as rh

NOW = datetime(2026, 12, 17, 12, 0)


def _run(hours_ago, *, ok=150, error=3, degraded=False, fetch="enabled", status="completed", job="campaign_refresh"):
    at = (NOW - timedelta(hours=hours_ago)).isoformat()
    summary = {"scrape_outcome_counts": {"ok": ok, "empty": 0, "error": error},
               "degraded": degraded, "tiktok_fetch": fetch}
    return {"id": hours_ago, "job_type": job, "status": status, "started_at": at, "finished_at": at,
            "summary": summary}


def test_run_state_names_partial_and_failed_runs():
    assert rh.run_state("completed", {"scrape_outcome_counts": {"ok": 5, "error": 0}}) == ("ok", "all reads done")
    assert rh.run_state("completed", {"scrape_outcome_counts": {"ok": 160, "error": 3}})[0] == "partial"
    assert rh.run_state("completed", {"degraded": True, "scrape_outcome_counts": {"ok": 0, "error": 9}}) == (
        "failed", "no account was read")
    assert rh.run_state("failed", {"error": "db down"}) == ("failed", "db down")
    assert rh.run_state("skipped", {"reason": "already_running"}) == ("skipped", "already_running")


def test_freshness_ignores_runs_that_did_not_read_tiktok():
    rows = [_run(1, fetch="skipped_on_this_host"), _run(2, ok=0, error=9, degraded=True), _run(5)]
    state = rh.freshness(rows, NOW)
    assert state["last_good_tiktok_run_id"] == 5 and state["stale"] is False
    assert rh.freshness([_run(20)], NOW)["stale"] is True
    assert rh.freshness([], NOW)["stale"] is True


class _DB:
    def __init__(self, rows):
        self.rows, self.made, self.moves = rows, [], []

    def get_cron_logs(self, limit=20):
        return self.rows

    def create_cron_log(self, job, status):
        self.made.append(job)
        return 77

    def transition_cron_log(self, log_id, old, new, summary=None):
        self.moves.append((old, new))
        return True


def _agent(configured=True, started=True):
    calls = []
    return calls, SimpleNamespace(
        is_configured=lambda: configured,
        dispatch_scrape=lambda slugs: calls.append(slugs) or (
            {"ok": True, "node": {"started": started}} if started is not None else {"ok": False}),
    )


def test_stale_read_starts_one_catchup_with_a_receipt():
    db = _DB([_run(1, fetch="skipped_on_this_host"), _run(20)])
    calls, agent = _agent()
    out = rh.ensure_fresh_tiktok(NOW, db=db, agent=agent)
    assert out["action"] == "catchup_started" and calls == [None]
    assert db.made == ["tiktok_catchup"] and db.moves == [("queued", "dispatching"), ("dispatching", "delegated")]

    pending = {"id": 77, "job_type": "tiktok_catchup", "status": "delegated",
               "started_at": (NOW - timedelta(minutes=40)).isoformat()}
    db2 = _DB([pending] + db.rows)
    calls2, agent2 = _agent()
    assert rh.ensure_fresh_tiktok(NOW, db=db2, agent=agent2)["action"] == "waiting_on_catchup"
    assert calls2 == []


def test_fresh_read_does_nothing_and_dead_ends_name_one_step():
    calls, agent = _agent()
    assert rh.ensure_fresh_tiktok(NOW, db=_DB([_run(3)]), agent=agent)["action"] == "none" and calls == []
    _, unconfigured = _agent(configured=False)
    out = rh.ensure_fresh_tiktok(NOW, db=_DB([_run(30)]), agent=unconfigured)
    assert out["action"] == "needs_person" and "LOCAL_AGENT_URL" in out["next_step"]
    _, refusing = _agent(started=None)
    out = rh.ensure_fresh_tiktok(NOW, db=_DB([_run(30)]), agent=refusing)
    assert out["action"] == "needs_person" and out["dispatch"] == "failed"


def test_health_view_reports_run_state_and_freshness(app, monkeypatch):
    from campaign_manager import db
    rows = [_run(1, fetch="skipped_on_this_host"), _run(4)]
    rows[0]["summary"].update(run_state="ok", run_state_reason="all reads done")
    monkeypatch.setattr(db, "get_cron_logs", lambda limit=20: rows)
    body = app.test_client().get("/api/scrape-tasks/health").get_json()
    assert body["history"][0]["run_state"] == "ok"
    assert body["history"][0]["tiktok_fetch"] == "skipped_on_this_host"
    assert body["tiktok_freshness"]["last_good_tiktok_run_id"] == 4
