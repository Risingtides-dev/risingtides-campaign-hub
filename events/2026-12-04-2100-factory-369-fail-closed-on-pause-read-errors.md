# Event: Railway watchdog fails closed on pause read errors and counts Railway read failures

- **Time** 2026-12-04 21:00 UTC
- **Agent** ocean-claude (claude-sonnet-5-5) on local
- **Worktree** risingtides-campaign-hub-369-d33f39, factory attempt 1
- **Type** Implementation (issue #369, part of #255)
- **Area** tools/railway-watchdog

`core::actions_paused` makes an error reading the KV `paused` key, or any nonblank value, skip recovery while preserving tries, health counters and incident; absent and whitespace-only values permit normal checks and queued alerts still drain. `core::record_read_failure` and the defaulted `State.read_failures` count consecutive Railway inventory read, `WORKSPACE_ID` and `WATCH` failures, alert once at five, keep the incident and attempts, and reset on the first successful inventory read; a missing `RAILWAY_TOKEN` stays unarmed and uncounted. The Worker has no lease, so there is no lease release path to change. README and tools/railway-watchdog/AGENTS.md updated; root AGENTS.md index lists the tool.

Verification on this uncommitted candidate head (local only): `cargo fmt --check`, `cargo test --locked` (22 passed, 1 ignored), `cargo clippy --locked --all-targets -- -D warnings`, `cargo check --locked --target wasm32-unknown-unknown`, `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings` all passed; `bash tests/smoke.sh` printed ALL PASS (pause/resume with a stopped unused-budget service, five failed Railway reads with no mutation or false recovery, then normal evaluation and incident close after a good read), fake secrets and local mocks only.

Not done: hosted Backend and watchdog gates have not run on this head; the read-only `.github/workflows/railway-watchdog.yml` gate is carried forward by AgentsWorld. Not merged, deployed or enabled. Eric must approve any source merge and Campaign Hub redeployment; the watchdog stays off; token provisioning, deployment and enablement each need separate authorization.
