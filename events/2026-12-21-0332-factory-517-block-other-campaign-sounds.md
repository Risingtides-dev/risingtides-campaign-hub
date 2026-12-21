time: [03:32] [21-12-26] UTC
agent: [ocean-antigravity (Ocean antigravity/gemini-4-neon-high)]
worktree: [517-3a4ff5]
issue: [517]
type: [fix]
area: [scheduler, sound-discovery]

Outcome: Confirmed that the scheduled campaign refresh cron is the writer adding another open campaign's sound to `additional_sounds`: `discover_original_sounds()` in `campaign_manager/services/matching.py` is called only from `_refresh_single_campaign()` in `campaign_manager/services/scheduler.py`, whereas `blueprints/campaigns.py` / `web_dashboard.py` are manual campaign edits and `repair_campaign_sounds()` in `campaign_manager/services/sound_heal.py` only cleans existing entries or copies sounds from earlier rounds of the same song. Updated `_refresh_single_campaign()` to union `{sid for sid, owner in (sound_owners or {}).items() if owner != slug}` into `blocked` passed as `blocked_ids` to `discover_original_sounds()`, matching the open-campaign ownership filter already used by `find_unregistered_sounds()`. Sounds owned by or pinned to the current campaign continue to work unchanged. Added `test_cron_never_adds_another_open_campaigns_sound` in `tests/test_sound_heal.py` (verified failing before the fix and passing after).

Verification: `.factory-scratch/venv/bin/python -m pytest -q tests/test_sound_heal.py` failed on the new test before the fix (1 failed, 17 passed) and passed after the fix (18 passed). Targeted regression run `.factory-scratch/venv/bin/python -m pytest -q tests/test_sound_heal.py tests/backend/test_services_matching.py tests/test_round_report_isolation.py` passed (70 passed).

Limits: No commit, push, PR, or deploy performed. Full backend CI suite runs in GitHub Actions on the PR. Post-deploy verification of the next morning's Mac Studio scraper log (`state/half2_auto_<date>.log`) requires Mac Studio access after merge and deploy.
