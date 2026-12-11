# Railway Watchdog

## Purpose

Cloudflare Worker (Rust, workers-rs) that revives stopped Railway services from outside Railway and alerts through one GitHub issue per incident.

## Ownership

- `src/core.rs` owns every decision (pure, host-testable): pause policy, read-failure streak, limits, alert text.
- `src/lib.rs` owns the Worker and Durable Object glue: Railway GraphQL, storage, GitHub.
- `tests/mock.mjs` and `tests/smoke.sh` own the local end-to-end check (fake secrets, local mocks).

## Local Contracts

- The KV `paused` key fails closed: a read error or any nonblank value skips every health check, billing call and Railway action and leaves tries, health counters, restore state and read-failure streak unchanged; queued alerts still drain. A paused tick still reads the Railway inventory (read-only) through `check`, and `core::paused_tick` closes an open incident through the `Close` message only when every watched environment was found and every watched service is up; a failed read or a missing environment leaves the incident open. Only an absent or whitespace-only value allows normal checks.
- Failure to read the Railway inventory, or an invalid `WORKSPACE_ID` or `WATCH`, increments `State.read_fail_streak` (defaulted, with `read_failures` accepted from older saved state), keeps the incident and attempts, performs no action and never reports recovery. The fifth consecutive failure alerts once; the first successful inventory read resets the streak. A missing `RAILWAY_TOKEN` stays unarmed and is not counted.
- The `WatchdogBrain` Durable Object owns state and a 90-second tick lease. Commit attempts before starting Railway actions or delivering queued alerts, stop starting work after 40 seconds, and save delivery results before releasing the lease. KV `state` is a diagnostic mirror.
- A truncated inventory view (`core::collect` sets `View.truncated` unless `pageInfo.hasNextPage` is explicitly `false` on projects, every project's environments and every watched environment's serviceInstances; an absent `pageInfo` counts as truncated, and `services_query` requests it) makes `check` take no health check, billing call or Railway action and call `core::truncated_tick`: tries, health streaks, billing-failure counters, the read-failure streak (except for a failed continuation, below) and any open incident are left unchanged, and nothing closes an incident. Empty, missing-environment and truncated unpaused ticks share one counter, `State.incomplete_views`; the third queues one alert through `incomplete_tick` with the fixed title "Railway watchdog: incomplete service inventory", and sets `State.truncation_noted` to stop repeats within the streak. Only a nonempty, nontruncated view with no missing watched environment resets `incomplete_views` and `truncation_noted`; `truncated_streak` is kept for compatibility and is reset with them, not used for the alert. A paused tick treats a truncated or missing-environment view as incomplete evidence and leaves every inventory counter unchanged.
- Project pagination (`Pages::add` in `src/lib.rs`) validates each fetched connection with `core::connection_valid` before merging its edges. A continuation cursor must be nonblank and unseen and is JSON-encoded into the query; the budget is eight pages of 25. A failed advertised continuation (after the first page) counts one read failure in `State.read_fail_streak` and still returns `core::truncated_tick`; a failed first page is an ordinary read failure.
- A watched environment absent after pagination finishes (`Inputs.missing_env`) keeps incidents open, because `decide` will not close one, but still allows billing-gated, database-first recovery in fully listed environments. `core::paused_tick` closes an incident only when every watched environment was found and every watched service is up.

## Work Guidance

- Use fake secrets and local mocks only. Never put token values in files, logs or alerts.
- Rollout holds: the watchdog stays off. Eric explicitly approved merging this source into the repository; that approval does not cover token provisioning, deployment or enablement. A human performs deployment, and token provisioning, deployment and enablement each need separate authorization. The Campaign Hub redeployment that follows a merge still needs Eric's approval.
- AgentsWorld carries the read-only `.github/workflows/railway-watchdog.yml` gate forward from the held source; require fresh hosted Backend and watchdog gates on each submitted head.

## Verification

Run in this directory: `cargo fmt --check`, `cargo test --locked`, `cargo clippy --locked --all-targets -- -D warnings`, `cargo check --locked --target wasm32-unknown-unknown`, `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings`; optionally `bash tests/smoke.sh` (needs wrangler, node, jq, worker-build).

## Child devlog Index

None.
