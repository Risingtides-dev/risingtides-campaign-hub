"""One run-status contract, and a TikTok read that never goes stale (FAILURES #4, #11).

Every campaign refresh records ``run_state`` in its summary: ``ok``,
``partial`` (some accounts failed, real posts still landed), ``failed`` or
``skipped``, with a one-line ``run_state_reason``. Health views read that,
never a proxy such as "a row was written".

TikTok is read only by the Studio scrape node (Railway's IP is blocked). If the
newest good TikTok read is older than ``STALE_AFTER`` the hub asks the node for
a catch-up run (at most once per ``DISPATCH_COOLDOWN``), with a receipt row. A
person is needed only when no node is configured or the node refuses, and the
health view names that.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# Runs are 09/15/21 Studio time: the longest normal gap is 12 h overnight.
STALE_AFTER = timedelta(hours=14)
DISPATCH_COOLDOWN = timedelta(hours=3)
CATCHUP_JOB = "tiktok_catchup"


def run_state(status: str, summary: dict) -> Tuple[str, str]:
    """``(state, reason)`` for one campaign refresh."""
    if status == "skipped":
        return "skipped", str(summary.get("reason") or "skipped")
    if status != "completed":
        return "failed", str(summary.get("error") or status or "failed")[:200]
    counts = summary.get("scrape_outcome_counts") or {}
    ok_accounts = int(counts.get("ok") or 0)
    errors = int(counts.get("error") or 0)
    if summary.get("degraded"):
        if ok_accounts > 0:
            return "partial", f"{errors} account(s) not read; {ok_accounts} read"
        return "failed", "no account was read"
    if errors:
        return "partial", f"{errors} account(s) not read; {ok_accounts} read"
    return "ok", "all reads done"


def _when(value) -> Optional[datetime]:
    """Naive US Eastern, the clock cron rows and ``now`` use."""
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if value.tzinfo is not None:
        from campaign_manager.db import EST
        value = value.astimezone(EST)
    return value.replace(tzinfo=None)


TIKTOK_READ_TIERS = ("ytdlp", "ytdlp_id", "apify")


def _tiktok_reads(summary: dict) -> int:
    """TikTok accounts actually read in this run. ``account_reads`` names the
    platform per account; older rows without it fall back to the run counts."""
    reads = summary.get("account_reads")
    if isinstance(reads, dict):
        return sum(1 for key, r in reads.items() if str(key).startswith("tiktok:")
                   and isinstance(r, dict) and r.get("tier") in TIKTOK_READ_TIERS)
    return int((summary.get("scrape_outcome_counts") or {}).get("ok") or 0)


def is_good_tiktok_run(row: dict) -> bool:
    if not str(row.get("job_type") or "").startswith("campaign_refresh") or row.get("status") != "completed":
        return False
    summary = row.get("summary") or {}
    if summary.get("tiktok_fetch") == "skipped_on_this_host":
        return False
    state = summary.get("run_state") or run_state("completed", summary)[0]
    return state in ("ok", "partial") and _tiktok_reads(summary) > 0


def freshness(rows: List[dict], now: datetime) -> Dict:
    """Age of the newest good TikTok read among cron rows (newest first)."""
    good = next((r for r in rows if is_good_tiktok_run(r)), None)
    at = _when((good or {}).get("finished_at") or (good or {}).get("started_at"))
    age = (now - at) if at else None
    return {
        "last_good_tiktok_run_id": (good or {}).get("id"),
        "last_good_tiktok_run_at": at.isoformat() if at else None,
        "age_hours": round(age.total_seconds() / 3600, 1) if age is not None else None,
        "stale": age is None or age > STALE_AFTER,
    }


def recent_refresh_rows(db) -> List[dict]:
    """Newest campaign refresh rows, fetched by job type so other jobs can
    never push a good read out of view."""
    return db.get_cron_logs(limit=30, job_type_prefix="campaign_refresh") or []


def ensure_fresh_tiktok(now: Optional[datetime] = None, *, db=None, agent=None) -> Dict:
    """If the TikTok read is stale, ask the scrape node for a catch-up run."""
    from campaign_manager import db as _default_db
    from campaign_manager.services import local_agent as _default_agent
    from campaign_manager.db import EST

    db = db or _default_db
    agent = agent or _default_agent
    now = now or datetime.now(EST).replace(tzinfo=None)
    state = freshness(recent_refresh_rows(db), now)
    if not state["stale"]:
        return {**state, "action": "none"}
    catchups = db.get_cron_logs(limit=5, job_type_prefix=CATCHUP_JOB) or []
    recent = [r for r in catchups if r.get("job_type") == CATCHUP_JOB
              and (_when(r.get("started_at")) or datetime.min) > now - DISPATCH_COOLDOWN]
    if recent:
        return {**state, "action": "waiting_on_catchup", "catchup_log_id": recent[0].get("id")}
    log_id = db.create_cron_log(CATCHUP_JOB, status="queued")
    if not agent.is_configured():
        step = "Set LOCAL_AGENT_URL and LOCAL_AGENT_TOKEN on the hub so it can start the Studio scrape."
        db.transition_cron_log(log_id, "queued", "failed", {"freshness": state, "next_step": step})
        return {**state, "action": "needs_person", "catchup_log_id": log_id, "next_step": step}
    if not db.transition_cron_log(log_id, "queued", "dispatching"):
        return {**state, "action": "receipt_closed", "catchup_log_id": log_id}
    result = agent.dispatch_scrape(None)
    node = result.get("node") or {}
    outcome = ("delegated" if result.get("ok") and node.get("started") is True
               else "skipped" if result.get("ok") and node.get("started") is False
               else "unknown" if result.get("outcome") == "unknown" else "failed")
    db.transition_cron_log(log_id, "dispatching", outcome, {"dispatch": result, "freshness": state})
    log.warning("TikTok read stale (%s h); catch-up %s (log %s)", state["age_hours"], outcome, log_id)
    action = "catchup_started" if outcome in ("delegated", "skipped") else "needs_person"
    out = {**state, "action": action, "catchup_log_id": log_id, "dispatch": outcome}
    if action == "needs_person":
        out["next_step"] = "The Studio scrape node did not accept a catch-up run: check its LaunchAgent and Tailscale link."
    return out
