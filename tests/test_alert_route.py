"""Hub items that need a person go down the Studio's escalate.sh road."""
import json
import subprocess

from campaign_manager.services import alert_route

SUMMARY = {
    "account_watchdog": {"open_alerts": [{
        "platform": "tiktok", "account": "@gone", "reason": "deleted",
        "next_step": "Replace this creator.", "campaigns": ["camp"],
    }]},
    "sound_candidates": [{"slug": "camp", "reason": "round_has_no_sound", "action": "Set the sound on camp."}],
}


def _fake(calls, fail=()):
    def run(cmd, **_kw):
        calls.append(cmd[2:])
        return subprocess.CompletedProcess(cmd, 1 if cmd[2] in fail else 0, "", "")
    return run


def test_open_items_are_sent_with_one_key_each(tmp_path):
    script = tmp_path / "escalate.sh"
    script.write_text("#!/bin/bash\n")
    calls = []
    alerts = alert_route.collect(SUMMARY)
    receipt = alert_route.route(alerts, tmp_path / "open.json", escalate=str(script), run=_fake(calls))
    assert receipt["sent"] == ["hub-acct-tiktok-gone", "hub-sound-camp-round_has_no_sound-"]
    assert calls[0] == ["hub-acct-tiktok-gone", "@gone (TT, deleted): Replace this creator. Campaigns: camp", "86400"]
    assert json.loads((tmp_path / "open.json").read_text())["open"] == receipt["sent"]


def test_fixed_items_are_cleared_and_a_failed_clear_is_retried(tmp_path):
    script = tmp_path / "escalate.sh"
    script.write_text("#!/bin/bash\n")
    state = tmp_path / "open.json"
    state.write_text(json.dumps({"open": ["hub-acct-tiktok-old", "hub-acct-tiktok-gone"]}))
    calls = []
    receipt = alert_route.route({}, state, escalate=str(script), run=_fake(calls, fail=("--clear",)))
    assert receipt["cleared"] == []
    assert json.loads(state.read_text())["open"] == ["hub-acct-tiktok-gone", "hub-acct-tiktok-old"]
    receipt = alert_route.route({}, state, escalate=str(script), run=_fake(calls))
    assert receipt["cleared"] == ["hub-acct-tiktok-gone", "hub-acct-tiktok-old"]
    assert json.loads(state.read_text())["open"] == []


def test_missing_road_is_reported_not_silent(tmp_path):
    receipt = alert_route.route(alert_route.collect(SUMMARY), tmp_path / "open.json",
                                escalate=str(tmp_path / "nope.sh"))
    assert receipt["route_missing"] is True and len(receipt["failed"]) == 2
