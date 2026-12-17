#!/usr/bin/env python3
"""Run the local active-campaign scrape and write an ops report."""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OUTPUT_ROOT = ROOT / "output" / "local-scraper"
RUNS_ROOT = OUTPUT_ROOT / "agent-runs"
LOCK_PATH = OUTPUT_ROOT / "active_campaigns_scrape.lock"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_env_file(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            values[key] = value
    return values


def load_local_env() -> Dict[str, Any]:
    loaded_files: List[str] = []
    loaded_names: List[str] = []
    for path in [
        OUTPUT_ROOT / ".env",
        OUTPUT_ROOT / "runtime" / "pi_node.env",
    ]:
        values = parse_env_file(path)
        if values:
            loaded_files.append(str(path))
        for key, value in values.items():
            os.environ.setdefault(key, value)
            loaded_names.append(key)
    return {
        "loaded_files": loaded_files,
        "loaded_names": sorted(set(loaded_names)),
    }


def pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def boot_id() -> str:
    """This boot's identity (macOS kern.bootsessionuuid, Linux boot_id)."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        pass
    try:
        out = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def pid_is_this_scraper(pid: int) -> bool:
    """A live pid that is no longer this script (pid reuse) does not own the lock."""
    try:
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell: keep the lock (safe side)
    return out.returncode != 0 or "pi_active_campaigns_scrape" in out.stdout or not out.stdout.strip()


def clear_stale_lock() -> bool:
    """FAILURES #18: the lock belongs to a live owner, never to a clock.

    Lock text is ``<pid> <boot id>``. It is stale only when that process is
    gone, the machine has rebooted since, or the pid now runs something else.
    A long run that is still alive keeps its lock however old it is (the
    wrapper bounds the run's wall time itself).
    """
    if not LOCK_PATH.exists():
        return False
    judged = LOCK_PATH.read_text(encoding="utf-8", errors="ignore")
    parts = judged.split()
    pid = int(parts[0]) if parts and parts[0].isdigit() else 0
    owner_boot = parts[1] if len(parts) > 1 else ""
    this_boot = boot_id()
    stale = (
        not pid
        or not pid_is_running(pid)
        or bool(owner_boot and this_boot and owner_boot != this_boot)
        or not pid_is_this_scraper(pid)
    )
    if stale:
        try:
            if LOCK_PATH.read_text(encoding="utf-8", errors="ignore") != judged:
                return False  # another run replaced it; that one is live
        except FileNotFoundError:
            return True  # another run cleared it first
        LOCK_PATH.unlink(missing_ok=True)
        return True
    return False


def acquire_lock() -> int:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    clear_stale_lock()
    fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, f"{os.getpid()} {boot_id()}".strip().encode("ascii"))
    return fd


def release_lock(fd: int) -> None:
    try:
        os.close(fd)
    finally:
        try:
            LOCK_PATH.unlink()
        except FileNotFoundError:
            pass


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


# FAILURES #13: a Hub database the proxy refuses is waited out (about 22
# minutes), not reported as a failed run. #19: a failed hand-off of links is
# retried. A column start-up could not add (it gave up on a busy table) is
# retried in the same run. All waits together stay within START_BUDGET_SECONDS
# so the scrape keeps at least 55 of the wrapper's 90 minutes: a timeout after
# a long wait must not look like a code failure (exit 124 pins old code).
DB_PROBE_WAITS = (10, 30, 60, 120, 300, 300, 300, 120)
DB_CONNECT_TIMEOUT = 10
DRIFT_RETRY_WAITS = (30, 90, 180)
EXPORT_RETRY_WAITS = (15, 45)
EXPORT_TIMEOUT = 120
START_BUDGET_SECONDS = 35 * 60


def worst_case_wait_seconds() -> int:
    """Longest time the run can spend outside the scrape itself."""
    probe = sum(DB_PROBE_WAITS) + (len(DB_PROBE_WAITS) + 1) * DB_CONNECT_TIMEOUT
    export = sum(EXPORT_RETRY_WAITS) + (len(EXPORT_RETRY_WAITS) + 1) * EXPORT_TIMEOUT
    return probe + sum(DRIFT_RETRY_WAITS) + export

# Exit code for "the world was not ready" (database down, schema missing).
# The wrapper records it as env-unavailable, which never pins old code.
EXIT_ENV_UNAVAILABLE = 78


class EnvironmentUnavailable(RuntimeError):
    """The run could not start for a reason outside this code."""


def fresh_database_url() -> str:
    """DATABASE_URL as the env files say now, so a rotated proxy host or port
    is picked up between attempts; the process environment otherwise."""
    for path in [OUTPUT_ROOT / ".env", OUTPUT_ROOT / "runtime" / "pi_node.env"]:
        value = parse_env_file(path).get("DATABASE_URL")
        if value:
            os.environ["DATABASE_URL"] = value
            return value
    return os.environ.get("DATABASE_URL", "")


def wait_for_database(url, waits=None, sleep=time.sleep, connect=None) -> Dict[str, Any]:
    """Connect once per attempt; retry with backoff. Never echoes the URL.
    `url` may be a callable, read again before every attempt. Every attempt is
    a new connection, so the host name is resolved again as well. Only a
    Postgres URL is probed (the Hub database); others are not ours to wait on."""
    waits = DB_PROBE_WAITS if waits is None else waits
    url_of = url if callable(url) else (lambda: url)
    errors: List[str] = []
    for attempt in range(len(waits) + 1):
        current = url_of()
        if connect is None and not current.startswith(("postgres://", "postgresql://", "postgresql+")):
            return {"ok": True, "attempts": attempt, "errors": errors, "skipped": "not a postgres url"}
        try:
            if connect is None:
                import psycopg2
                psycopg2.connect(re.sub(r"^postgres(?:ql)?\+\w+://", "postgresql://", current),
                                 connect_timeout=DB_CONNECT_TIMEOUT).close()
            else:
                connect(current)
            return {"ok": True, "attempts": attempt + 1, "errors": errors}
        except Exception as exc:  # psycopg2.OperationalError and friends
            errors.append(type(exc).__name__)
            if attempt < len(waits):
                sleep(waits[attempt])
    return {"ok": False, "attempts": len(waits) + 1, "errors": errors}


def probe_url_source():
    """First attempt: the URL this run started with; later ones: re-read."""
    calls = []

    def current() -> str:
        calls.append(1)
        return os.environ.get("DATABASE_URL", "") if len(calls) == 1 else fresh_database_url()
    return current


def export_queue_with_retry(waits=None, sleep=time.sleep, export=None) -> Dict[str, Any]:
    waits = EXPORT_RETRY_WAITS if waits is None else waits
    export = export or export_queue
    result: Dict[str, Any] = {}
    for attempt in range(len(waits) + 1):
        result = export()
        result["attempts"] = attempt + 1
        if result.get("ok"):
            return result
        if attempt < len(waits):
            sleep(waits[attempt])
    return result


def export_queue() -> Dict[str, Any]:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, "tools/yt-scraper/export_hub_queue_links.py", "--limit", "500"],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            timeout=EXPORT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "error": "timeout",
                "duration_seconds": round(time.monotonic() - started, 3)}
    parsed: Dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = {}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "duration_seconds": round(time.monotonic() - started, 3),
        "parsed": parsed,
        "stdout_tail": proc.stdout[-2000:],
        "stderr_tail": proc.stderr[-2000:],
    }


def env_snapshot(env_info: Dict[str, Any]) -> Dict[str, Any]:
    cookies_file = os.environ.get("TIKTOK_COOKIES_FILE", "").strip()
    return {
        **env_info,
        "database_url_set": bool(os.environ.get("DATABASE_URL")),
        "cookies_file_set": bool(cookies_file),
        "cookies_file_exists": bool(cookies_file and Path(cookies_file).exists()),
        "cookies_from_browser": os.environ.get("TIKTOK_COOKIES_FROM_BROWSER", "").strip(),
        "impersonation_enabled": os.environ.get("TIKTOK_IMPERSONATE", "").strip().lower() in {"1", "true", "yes"},
        "impersonation_target": os.environ.get("TIKTOK_IMPERSONATE_TARGET", "").strip(),
        "proxy_configured": bool(os.environ.get("TIKTOK_PROXY", "").strip()),
        "secret_values_redacted": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", help="run campaign_refresh; otherwise only preflight")
    parser.add_argument("--write-report", action="store_true", help="write report under output/local-scraper/agent-runs")
    parser.add_argument("--export", action="store_true", help="export the hydrated queue after the run")
    parser.add_argument("--no-proxy", action="store_true", help="unset TIKTOK_PROXY for this local run")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = RUNS_ROOT / run_id
    started_at = now_iso()
    started = time.monotonic()
    report: Dict[str, Any] = {
        "ok": False,
        "mode": "active_campaigns_scrape",
        "started_at": started_at,
        "run": bool(args.run),
        "run_dir": str(run_dir),
    }

    fd = None
    try:
        fd = acquire_lock()
        env_info = load_local_env()
        if args.no_proxy:
            os.environ.pop("TIKTOK_PROXY", None)
            report["proxy_disabled_for_run"] = True
        report["environment"] = env_snapshot(env_info)

        if not os.environ.get("DATABASE_URL"):
            raise RuntimeError("DATABASE_URL is required for local campaign_refresh")
        report["database_probe"] = wait_for_database(probe_url_source())
        if not report["database_probe"]["ok"]:
            raise EnvironmentUnavailable("Hub database unreachable after "
                                         f"{report['database_probe']['attempts']} attempts")

        from sqlalchemy.exc import OperationalError
        from campaign_manager import db as _db
        from campaign_manager.services.scheduler import run_campaign_refresh

        # The boot self-heal adds missing columns. One it could not add (a
        # busy table) is tried again a few minutes later in this run, rather
        # than losing the slot; anything still missing would fail mid-run
        # after partial writes, so then stop here and name it.
        retries: List[Dict[str, List[str]]] = []
        for wait in [*DRIFT_RETRY_WAITS, None]:
            try:
                _db.init()
                drift = _db.schema_drift(_db.SCRAPE_TABLES)
            except OperationalError as exc:
                raise EnvironmentUnavailable(
                    "Hub database dropped during start: " + type(getattr(exc, "orig", exc)).__name__) from None
            if not drift or wait is None:
                break
            retries.append(drift)
            time.sleep(wait)
        report["schema_probe"] = {"ok": not drift, "missing": drift, "retried": retries}
        if drift:
            raise EnvironmentUnavailable("Hub database is missing " + "; ".join(
                t + ": " + ", ".join(cols) for t, cols in sorted(drift.items())))
        active_campaigns = _db.list_campaigns(exclude_completed=True)
        report["active_campaigns_excluding_completed"] = len(active_campaigns)

        if args.run:
            refresh_result = run_campaign_refresh()
            summary = refresh_result.get("summary") or {}
            report["cron_log"] = {
                "id": refresh_result.get("id"),
                "status": refresh_result.get("status"),
                "started_at": refresh_result.get("started_at"),
                "finished_at": refresh_result.get("finished_at"),
                "campaigns_refreshed": summary.get("campaigns_refreshed"),
                "campaigns_failed": summary.get("campaigns_failed"),
                "total_new_matches": summary.get("total_new_matches"),
                "total_videos_checked": summary.get("total_videos_checked"),
                "creators_scraped_total": summary.get("creators_scraped_total"),
                "scrape_outcome_counts": summary.get("scrape_outcome_counts"),
                "empty_creator_rate": summary.get("empty_creator_rate"),
                "degraded": summary.get("degraded"),
                "auto_dedupe": summary.get("auto_dedupe"),
                # Which tier read each account (ytdlp, ytdlp_id, apify, phone)
                # or why it is still waiting, and what needs a person.
                "account_tiers": summary.get("account_tiers"),
                "account_reads": summary.get("account_reads"),
                "renamed_accounts": summary.get("renamed_accounts"),
                "apify_fallback": summary.get("apify_fallback"),
                "account_watchdog": summary.get("account_watchdog"),
                "self_heal_errors": summary.get("self_heal_errors"),
                # Every TikTok account the phone tier should read (uncapped).
                "phone_tier_handles": summary.get("phone_tier_handles"),
                "sound_repairs": summary.get("sound_repairs"),
                "sound_candidates": summary.get("sound_candidates"),
                "errors": (
                    summary.get("errors")
                    or ([summary.get("error")] if summary.get("error") else [])
                )[:10],
            }
            # Items that need a person go down the Studio's one alert road
            # (escalate.sh: phone, Slack, GitHub issue, with receipts); items
            # that fixed themselves are cleared there.
            try:
                from campaign_manager.services import alert_route
                report["alerts"] = alert_route.route(
                    alert_route.collect(summary), OUTPUT_ROOT / "hub_alerts_open.json")
            except Exception as exc:  # alerting must not fail the scrape
                report["alerts"] = {"error": type(exc).__name__}
            status = refresh_result.get("status")
            report["scrape_outcome"] = status
            # A partial run (some accounts errored but others came back) still
            # landed real posts, so it is a completed run, flagged "partial".
            # Only a run that brought back no account at all is a failure.
            counts = summary.get("scrape_outcome_counts") or {}
            accounts_ok = int(counts.get("ok") or 0)
            degraded = bool(summary.get("degraded"))
            report["partial"] = status == "completed" and degraded and accounts_ok > 0
            report["ok"] = (
                status == "skipped" and summary.get("reason") == "already_running"
            ) or (
                status == "completed" and (not degraded or accounts_ok > 0)
            )
            if status == "skipped":
                report["skipped"] = True
                report["skip_reason"] = summary.get("reason")
        else:
            report["ok"] = True

        if args.export and not report.get("skipped"):
            core_ok = bool(report["ok"])
            report["export"] = export_queue_with_retry()
            report["ok"] = bool(core_ok and report["export"].get("ok"))
            if core_ok and not report["export"].get("ok"):
                report["failure_stage"] = "export"

        report["finished_at"] = now_iso()
        report["duration_seconds"] = round(time.monotonic() - started, 1)
        if args.write_report:
            write_json(run_dir / "report.json", report)
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
        # The launchd wrapper maps this reserved no-op code to a neutral
        # skipped status rather than a completed or failed scrape.
        return (
            76 if report.get("ok") and report.get("skip_reason") == "already_running"
            else 77 if report.get("failure_stage") == "export"
            else 0 if report["ok"] else 1
        )
    except FileExistsError:
        report.update({
            "ok": False,
            "error": f"active campaign scrape lock exists: {LOCK_PATH}",
            "finished_at": now_iso(),
            "duration_seconds": round(time.monotonic() - started, 1),
        })
        if args.write_report:
            write_json(run_dir / "report.json", report)
        print(json.dumps(report, indent=2, sort_keys=True, default=str), file=sys.stderr)
        # Another scrape (a manual run) holds the lock: a skip, not a failure,
        # so it never pins old code.
        return 76
    except EnvironmentUnavailable as exc:
        report.update({
            "ok": False,
            "error": str(exc),
            "failure_stage": "environment",
            "finished_at": now_iso(),
            "duration_seconds": round(time.monotonic() - started, 1),
        })
        if args.write_report:
            write_json(run_dir / "report.json", report)
        print(json.dumps(report, indent=2, sort_keys=True, default=str), file=sys.stderr)
        return EXIT_ENV_UNAVAILABLE
    except Exception as exc:
        report.update({
            "ok": False,
            "error": str(exc),
            "finished_at": now_iso(),
            "duration_seconds": round(time.monotonic() - started, 1),
        })
        if args.write_report:
            write_json(run_dir / "report.json", report)
        print(json.dumps(report, indent=2, sort_keys=True, default=str), file=sys.stderr)
        return 1
    finally:
        if fd is not None:
            release_lock(fd)


if __name__ == "__main__":
    raise SystemExit(main())
