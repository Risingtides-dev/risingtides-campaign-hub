# Pagination hardening: reject incomplete Railway pages before watchdog recovery

- Agent: Claude Sonnet 4.6 (session https://claude.ai/code/session_01B8ZPQ1Ts7qRcgAr6yAMdWc, issue #478)
- Hardened the Railway project-listing pagination loop against malformed or adversarial responses:
  - **JSON-encoded cursors**: `services_query` now encodes the continuation cursor via `serde_json::to_string`, so any special characters in Railway-issued cursors are properly escaped.
  - **Blank cursor**: an empty `endCursor` stops pagination and marks the tick truncated without incrementing `read_fail_streak`.
  - **Repeated cursor**: a cursor equal to the one just sent is detected as a loop and marks the tick truncated without incrementing `read_fail_streak`.
  - **Malformed edges**: a non-array `projects.edges` on the initial page returns the existing read-failure path; on a continuation page it marks the tick truncated (no extra read-failure).
  - **Continuation failure**: a network/API error on page > 0 preserves the partial inventory as truncated evidence and counts one read failure, instead of discarding all progress like an initial page failure.
  - **Missing identity fields**: a service instance missing `serviceId` or `serviceName` marks the whole view truncated rather than silently skipping the service.
- New host tests in `core.rs`: two-project page merge, missing-serviceId/Name truncation, app-only cutoff preserving saved recovery state, database-first ordering after a truncated tick even when app is listed first.
- `tests/mock.mjs` extended with `paginateAt`, `failContinuation`, `blankCursor`, `repeatCursor` world flags.
- `tests/smoke.sh` extended with three new pagination E2E scenarios (continuation failure, blank cursor, repeated cursor).
- README "Truncated views" and "Truncated inventory guard" sections updated.
- Verification: `cargo fmt --check`, `cargo test --locked` (60 passed, 1 ignored), `cargo clippy --locked --all-targets`, `cargo check/clippy --target wasm32-unknown-unknown` — all pass.
