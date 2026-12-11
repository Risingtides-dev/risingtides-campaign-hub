# Prove a truncated view reads nothing (#488)

- Time: 2026-12-11 09:09 UTC
- Agent: grok (grok grok-4.7), studio; factory run risingtides-campaign-hub-488-b8b3bb, attempt 1
- Worktree: `factory/488-prove-a-truncated-view-reads-not-b8b3bb`
- Type: test; area: `tools/railway-watchdog`
- Outcome: the smoke section "truncated inventory: guard blocks recovery until view is complete" now checks the zero-read guarantee. Around the `truncatedEnvs: ["e3"]` tick it snapshots health, billing and deployment-history reads and the saved recovery state (dropping `read_fail_streak`, `truncated_streak` and `incomplete_views`), then expects those reads and that state to be unchanged. It also expects `incomplete_views` to advance by one with `truncated_streak`, and `read_fail_streak` to stay put because a nested truncation is not a failed continuation. Nothing in `src/` or `README.md` changed. The watchdog stays off.
- Verification: in `tools/railway-watchdog`, `bash -n tests/smoke.sh` passed. `MOCK_PORT=28797 DEV_PORT=28798 bash tests/smoke.sh` printed ALL PASS, including "no health, billing or deployment-history reads", "saved recovery state preserved", "incomplete view counted alongside truncated streak" and "nested truncation leaves read_fail_streak unchanged". `git diff --check` was clean. The smoke diff is 10 insertions and 1 deletion.
- Release limitations: fake secrets and the local mock only. No production credentials, provisioning, deployment, enablement or workflow changes. The watchdog stays off; Eric retains release approvals.
