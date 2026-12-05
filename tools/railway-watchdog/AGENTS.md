# Railway Watchdog

## Purpose

Cloudflare Worker (Rust, workers-rs) that revives stopped Railway services from outside Railway and alerts through one GitHub issue per incident.

## Ownership

- `src/core.rs` owns every decision (pure, host-testable): pause policy, read-failure streak, limits, alert text.
- `src/lib.rs` owns the Worker and Durable Object glue: Railway GraphQL, storage, GitHub.
- `tests/mock.mjs` and `tests/smoke.sh` own the local end-to-end check (fake secrets, local mocks).

## Local Contracts

- The KV `paused` key fails closed: a read error or any nonblank value skips health checks, billing calls and every Railway action and leaves tries, health counters and read-failure streak unchanged; queued alerts still drain. Only an absent or whitespace-only value allows normal checks. A paused tick reads the Railway inventory once and closes an open incident (existing Close message) only when every watched service is up and no watched environment is missing; that all-clear also resets the read-failure and billing-failure streaks, as an unpaused all-clear does, so a later outage alerts again instead of blocking recovery silently. Any other paused outcome (a read failure, a stopped service, a missing environment) changes nothing.
- Failure to read the Railway inventory, or an invalid `WORKSPACE_ID` or `WATCH`, increments `State.read_failures` (defaulted, so older saved state loads), keeps the incident and attempts, performs no action and never reports recovery. The fifth consecutive failure alerts once; the first successful inventory read resets the streak. A missing `RAILWAY_TOKEN` stays unarmed and is not counted.
- The `WatchdogBrain` Durable Object owns state and a 90-second tick lease. Commit attempts before starting Railway actions or delivering queued alerts, stop starting work after 40 seconds, and save delivery results before releasing the lease. KV `state` is a diagnostic mirror.

## Work Guidance

- Use fake secrets and local mocks only. Never put token values in files, logs or alerts.
- Rollout holds: the watchdog stays off. Eric (ecfromthedc) explicitly approved merging this Worker's source into the Campaign Hub monorepo as a separate deployment artifact (the Flask Dockerfile is unaffected); he must also approve the resulting Campaign Hub redeployment. Token provisioning (`RAILWAY_TOKEN`, optional `GITHUB_TOKEN`, via `wrangler secret put` by a human), deployment (`wrangler deploy`) and enablement (review `WATCH` first; the cron fires every minute once deployed) each need separate human authorization.
- Agents must not run `wrangler deploy`, provision secrets, change `.github/workflows/` or the `wrangler.toml` schedule, or touch the Campaign Hub app from this directory's work.
- AgentsWorld carries the read-only `.github/workflows/railway-watchdog.yml` gate forward from the held source; require fresh hosted Backend and watchdog gates on each submitted head.

## Verification

Run in this directory: `cargo fmt --check`, `cargo test --locked`, `cargo clippy --locked --all-targets -- -D warnings`, `cargo check --locked --target wasm32-unknown-unknown`, `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings`; optionally `bash tests/smoke.sh` (needs wrangler, node, jq, worker-build).

## Child devlog Index

None.
