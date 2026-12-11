# Resolve truncated-view smoke conflict (#489)

- Time: 2026-12-11 10:07 UTC
- Agent: grok (grok grok-4.7), studio; factory run risingtides-campaign-hub-489-019e84, attempt 1
- Worktree: `489-019e84`; branch `claude/issue-488-truncated-view-reads-nothing`
- Type: conflict resolution; area: `tools/railway-watchdog`
- Outcome: Removed the conflict markers in `tools/railway-watchdog/tests/smoke.sh`. The truncated-inventory tick now keeps main's snapshots and expects (`read_fail_streak` as `rf`, `incomplete_views` as `iv`, "no health, billing or deployment-history reads", "incomplete view counted alongside truncated streak", "nested truncation leaves read_fail_streak unchanged") and this PR's snapshots and expects (`incomplete_views // 0` as `iviews`, `read_fail_streak` as `fail_streak`, "no health, billing or history reads", "incomplete_views advanced alongside truncated_streak", "read_fail_streak unchanged by truncation"). Both sides' "saved recovery state preserved" check is kept. One tick still follows the combined snapshots. Main's later pagination cases stay. No `src/` change. The watchdog stays off.
- Verification: `bash -n tools/railway-watchdog/tests/smoke.sh` passed. `git diff --check -- tools/railway-watchdog/tests/smoke.sh` passed. No conflict markers remain in that file. `MOCK_PORT=28997 DEV_PORT=28998 bash tools/railway-watchdog/tests/smoke.sh` printed ALL PASS and exited 0, including both truncated-view read checks. The full repository suite was not run.
- Release limitations: fake secrets and the local mock only. No production credentials, provisioning, deployment, enablement, staging, or workflow changes. The watchdog stays off; Eric retains release approvals.
