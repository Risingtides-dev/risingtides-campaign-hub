# Issue #366 — Block Railway recovery when the spending cap is unreadable

- Time: 2026-12-04 21:16 EST
- Agent: codex
- Worktree: `366-06b862` on `factory/366-block-railway-recovery-when-the-06b862`
- Type: watchdog reliability and regression coverage
- Area: `tools/railway-watchdog`

Automatic recovery now requires an explicit no-cap or under-cap reading. Unknown billing
blocks recovery without recording attempts, queues one alert at three consecutive recovery
checks, and resets on a readable reply or a tick without a recovery need.

`cargo +1.97.1 test --locked` passed 25 host tests. The ignored dry run passed separately
with a synthetic inventory snapshot. Formatting, host Clippy, and mock script syntax checks
passed. An in-process check exercised the mock's clear, error, and clear responses. Locked
Wasm check and Clippy could not fetch uncached `strum` from `static.crates.io` due to DNS
failure. Wrangler smoke could not start because `worker-build` was unavailable. A direct
loopback listener check also failed with `EPERM`.

Draft source only. Keep the watchdog off. Eric must approve source merge and the resulting
Campaign Hub redeployment. Token provisioning, watchdog deployment, and enablement require
separate authorization.
