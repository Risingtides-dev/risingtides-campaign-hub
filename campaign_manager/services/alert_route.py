"""Hand the hub's "needs a person" items to the Studio's one alert road.

The Studio already has a single delivery path with receipts: the scrape
skill's ``scripts/escalate.sh KEY TEXT [EVERY_SECONDS]`` (phone, then Jake's
Slack, then one GitHub issue per key) and ``escalate.sh --clear KEY`` once the
fault is gone. The hub adds no Slack secret of its own on the Studio; after
each run it calls that script for every open item and clears every item that
fixed itself since the last run.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Dict, Optional

DEFAULT_ESCALATE = "~/dev/jake/scraper/.claude/skills/rising-tides-scrape/scripts/escalate.sh"
# An open item is re-sent at most once a day (escalate.sh keeps the receipt).
RESEND_SECONDS = 86400
CALL_TIMEOUT_SECS = 90


def _key(*parts: str) -> str:
    return "hub-" + "-".join(re.sub(r"[^A-Za-z0-9._]+", "_", p or "") for p in parts)


def collect(summary: dict) -> Dict[str, str]:
    """``{key: text}`` for everything in a run summary that needs a person."""
    out: Dict[str, str] = {}
    watch = summary.get("account_watchdog") or {}
    for a in watch.get("open_alerts") or []:
        site = "IG" if a.get("platform") == "instagram" else "TT"
        where = ", ".join(a.get("campaigns") or []) or "no active campaign"
        out[_key("acct", a.get("platform", ""), (a.get("account") or "").lstrip("@"))] = (
            f"{a.get('account')} ({site}, {a.get('reason')}): {a.get('next_step')} Campaigns: {where}")
    for c in summary.get("sound_candidates") or []:
        out[_key("sound", c.get("slug", ""), c.get("reason", ""), c.get("sound_id", ""))] = c.get("action", "")
    for dep, problems in (summary.get("contract_problems") or {}).items():
        if dep.endswith("_stale"):
            out[_key("contract", dep)] = (
                f"The tracker stats pull has stopped logging runs ({'; '.join(problems[:3])}). "
                "Next step: check the web app is up and its tides_tracker_pull job is scheduled. "
                "This clears on the next fresh pull.")
            continue
        out[_key("contract", dep)] = (
            f"Upstream {dep} changed shape ({'; '.join(problems[:3])}). The hub refuses its data "
            "until fixed. Next step: update campaign_manager/services/contracts.py, the parser "
            "and tests/fixtures/contracts/ to the new shape.")
    if summary.get("self_heal_errors"):
        out[_key("selfheal")] = ("Self-heal step failed: " + "; ".join(summary["self_heal_errors"][:5])
                                 + ". Next step: check the hub scrape run log.")
    return {k: v for k, v in out.items() if v}


def route(alerts: Dict[str, str], state_path: Path, *, escalate: Optional[str] = None,
          run: Callable = subprocess.run) -> dict:
    """Send open items, clear fixed ones. Returns a receipt for the run report."""
    script = Path(os.path.expanduser(escalate or os.environ.get("HUB_ESCALATE") or DEFAULT_ESCALATE))
    try:
        previous = set(json.loads(state_path.read_text()).get("open") or [])
    except (OSError, ValueError, AttributeError):
        previous = set()
    receipt = {"route": str(script), "sent": [], "failed": [], "cleared": [], "open": sorted(alerts)}
    if not script.is_file():
        # Keep the old open set so the clears still happen once the road exists.
        receipt["route_missing"] = True
        receipt["failed"] = sorted(alerts)
        return receipt

    def call(*args: str) -> bool:
        try:
            done = run(["bash", str(script), *args], capture_output=True, text=True,
                       timeout=CALL_TIMEOUT_SECS)
            return done.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    for key, text in sorted(alerts.items()):
        (receipt["sent"] if call(key, text, str(RESEND_SECONDS)) else receipt["failed"]).append(key)
    for key in sorted(previous - set(alerts)):
        if call("--clear", key):
            receipt["cleared"].append(key)
    # A key whose clear failed stays tracked, so the next run clears it.
    still = set(alerts) | (previous - set(alerts) - set(receipt["cleared"]))
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"open": sorted(still)}, indent=2))
        tmp.replace(state_path)
    except OSError as exc:
        receipt["state_error"] = type(exc).__name__
    return receipt
