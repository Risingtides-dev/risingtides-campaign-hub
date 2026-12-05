# Watchdog smoke: restore lab fixture before paused-closure case

Agent: ocean-claude (claude-code/claude-sonnet-5-5), factory run attempt 1.

Codex review of #387 found that `tools/railway-watchdog/tests/smoke.sh` left the `lab` mock service down (from the spending-cap case) when it expected the paused tick to close the incident. Setup now marks both `pg` and `lab` up so the inventory is genuinely all-services-up. Verified with `bash -n tests/smoke.sh`; the full smoke needs Wrangler and was not run.
