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


def _of_type(rows, prefix):
    return [r for r in rows if not prefix or str(r.get("job_type")).startswith(prefix)]


def test_only_tiktok_reads_make_a_good_tiktok_read():
    ig_only = _run(2)
    ig_only["summary"]["account_reads"] = {"tiktok:a": {"tier": "failed"}, "instagram:b": {"tier": "apify"}}
    assert rh.is_good_tiktok_run(ig_only) is False
    ig_only["summary"]["account_reads"]["tiktok:c"] = {"tier": "ytdlp_id"}
    assert rh.is_good_tiktok_run(ig_only) is True


def test_aware_times_are_read_on_the_eastern_clock():
    from datetime import timezone
    row = _run(0)
    row["finished_at"] = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)  # 18:00 Eastern
    assert rh.freshness([row], NOW)["age_hours"] == 18.0
    row["finished_at"] = "2026-12-16T23:00:00Z"
    assert rh.freshness([row], NOW)["age_hours"] == 18.0


def test_other_jobs_never_push_the_good_read_out_of_view():
    noise = [_run(0, job="tracker_sync") for _ in range(80)]
    db = _DB(noise + [_run(3)])
    calls, agent = _agent()
    assert rh.ensure_fresh_tiktok(NOW, db=db, agent=agent)["action"] == "none" and calls == []


class _DB:
    def __init__(self, rows):
        self.rows, self.made, self.moves = rows, [], []

    def get_cron_logs(self, limit=20, job_type_prefix=None):
        return _of_type(self.rows, job_type_prefix)[:limit]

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
    unset = _DB([_run(30)])
    out = rh.ensure_fresh_tiktok(NOW, db=unset, agent=unconfigured)
    assert out["action"] == "needs_person" and "LOCAL_AGENT_URL" in out["next_step"]
    assert unset.moves == [("queued", "failed")]  # a receipt, so the cooldown applies
    _, refusing = _agent(started=None)
    out = rh.ensure_fresh_tiktok(NOW, db=_DB([_run(30)]), agent=refusing)
    assert out["action"] == "needs_person" and out["dispatch"] == "failed"


def test_health_view_reports_run_state_and_freshness(app, monkeypatch):
    from campaign_manager import db
    rows = [_run(1, fetch="skipped_on_this_host"), _run(4)]
    rows[0]["summary"].update(run_state="ok", run_state_reason="all reads done")
    monkeypatch.setattr(db, "get_cron_logs",
                        lambda limit=20, job_type_prefix=None: _of_type(rows, job_type_prefix)[:limit])
    body = app.test_client().get("/api/scrape-tasks/health").get_json()
    assert body["history"][0]["run_state"] == "ok"
    assert body["history"][0]["tiktok_fetch"] == "skipped_on_this_host"
    assert body["tiktok_freshness"]["last_good_tiktok_run_id"] == 4


def test_a_catchup_that_cannot_start_reaches_a_person(monkeypatch):
    from campaign_manager.services import run_health, scheduler
    posted = []
    client = SimpleNamespace(chat_postMessage=lambda **kw: posted.append(kw["text"]))
    monkeypatch.setattr(scheduler, "_get_slack_client", lambda: client)
    monkeypatch.setattr(scheduler, "_get_cron_channel", lambda: "#cron")
    monkeypatch.setattr(run_health, "ensure_fresh_tiktok", lambda: {
        "action": "needs_person", "age_hours": 19.5, "next_step": "Set LOCAL_AGENT_URL."})
    out = scheduler.run_tiktok_freshness_check()
    assert out["slack_delivered"] is True and "19.5 hours" in posted[0] and "LOCAL_AGENT_URL" in posted[0]
    monkeypatch.setattr(run_health, "ensure_fresh_tiktok", lambda: {"action": "none"})
    assert "slack_delivered" not in scheduler.run_tiktok_freshness_check() and len(posted) == 1
