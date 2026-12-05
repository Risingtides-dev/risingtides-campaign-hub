# Issue #365 — Lease Railway watchdog runs and save attempts before acting

- Time 2026-12-04 21:33 EST
- Agent codex
- Worktree `365-8501d1` on `factory/365-lease-railway-watchdog-runs-and-8501d1`
- Type watchdog reliability and regression coverage
- Area `tools/railway-watchdog`

The `WatchdogBrain` Durable Object issues a 90-second owner lease, saves attempts before
dispatch, and saves outbox delivery results when releasing the lease. Ticks stop starting
action and alert work after 40 seconds. KV keeps the pause key and a best-effort state
mirror. The Worker starts with empty Durable Object state on first use. The overlap smoke
case uses its own previously healthy service and a delayed synthetic inventory response.

`cargo fmt --check`, `bash -n tests/smoke.sh`, `node --check tests/mock.mjs`, and an in-process
fixture check passed. The four locked Rust test, lint, and build checks were blocked by
unavailable dependencies. All four passed in a scratch copy with cached dependencies
including `worker` 0.8.5. The host tests passed 27 cases, including overlap after lease
expiry and stale owners, with one ignored replay. `bash tests/smoke.sh` stopped at missing
`worker-build`. A direct loopback bind also returned `EPERM`.

Draft source only. Keep the watchdog off. Eric must approve source merge and Campaign Hub
redeployment. Token provisioning, watchdog deployment, and enablement each require separate
authorization.
