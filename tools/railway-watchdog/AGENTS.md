# Railway Watchdog

## Purpose

Cloudflare Worker (Rust, workers-rs) that revives stopped Railway services from outside Railway and alerts through one GitHub issue per incident.

## Ownership

- `src/core.rs` owns every decision (pure, host-testable): pause policy, read-failure streak, limits, alert text.
- `src/lib.rs` owns the Worker and Durable Object glue: Railway GraphQL, storage, GitHub.
- `tests/mock.mjs` and `tests/smoke.sh` own the local end-to-end check (fake secrets, local mocks).

## Local Contracts

- The KV `paused` key fails closed: a read error or any nonblank value skips every check and Railway action and leaves tries, health counters, incident and read-failure streak unchanged; queued alerts still drain. Only an absent or whitespace-only value allows normal checks.
- Failure to read the Railway inventory, or an invalid `WORKSPACE_ID` or `WATCH`, increments `State.read_fail_streak` (defaulted, with `read_failures` accepted from older saved state), keeps the incident and attempts, performs no action and never reports recovery. The fifth consecutive failure alerts once; the first successful inventory read resets the streak. A missing `RAILWAY_TOKEN` stays unarmed and is not counted.
- The `WatchdogBrain` Durable Object owns state and a 90-second tick lease. Commit attempts before starting Railway actions or delivering queued alerts, stop starting work after 40 seconds, and save delivery results before releasing the lease. KV `state` is a diagnostic mirror.

## Work Guidance

- Use fake secrets and local mocks only. Never put token values in files, logs or alerts.
- Rollout holds: the watchdog stays off. Eric must approve any source merge and the resulting Campaign Hub redeployment. Token provisioning, deployment and enablement each need separate authorization.
- AgentsWorld carries the read-only `.github/workflows/railway-watchdog.yml` gate forward from the held source; require fresh hosted Backend and watchdog gates on each submitted head.

## Verification

Run in this directory: `cargo fmt --check`, `cargo test --locked`, `cargo clippy --locked --all-targets -- -D warnings`, `cargo check --locked --target wasm32-unknown-unknown`, `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings`; optionally `bash tests/smoke.sh` (needs wrangler, node, jq, worker-build).

## Child devlog Index

None.
