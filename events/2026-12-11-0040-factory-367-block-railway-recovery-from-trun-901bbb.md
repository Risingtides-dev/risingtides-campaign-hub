# Railway watchdog PR #393 conflict resolution

- Time: 2026-12-11 00:40 EST.
- Agent: codex (codex), studio; factory run risingtides-campaign-hub-393-bd71b3, attempt 1.
- Worktree: `/Users/rt-studio-mac/factory/worktrees/Risingtides-dev/risingtides-campaign-hub/393-bd71b3`.
- Type / area: conflict resolution / `tools/railway-watchdog`.
- Outcome: resolved README, core, Worker glue and mock conflicts. Kept main's pause policy, billing checks, tick lease, deployment selection and canonical saved-state names alongside PR #393's strict paginated inventory guard. Failed continuations count toward both failure streaks; complete reads resume database-first recovery; incomplete views cannot close incidents. Unified inventory alerts avoid duplicates across mixed empty, missing-environment and truncated views. Kept every main test and the PR's legacy-state behavior; added multipage/malformed-connection and paused-truncation coverage.
- Smoke updates: use `read_fail_streak`, finish the pagination fixture before single-page overlap checks, and explicitly create temporary files inside `TMPDIR` on macOS.
- Verification (from repository root):
  - `cargo test --locked --manifest-path tools/railway-watchdog/Cargo.toml`: 59 passed, 0 failed, 1 intentionally ignored snapshot replay.
  - `bash tools/railway-watchdog/tests/smoke.sh`: ALL PASS against local fake Railway, health and GitHub endpoints. Used workspace scratch paths, worker-build 0.8.7, wasm-bindgen 0.2.129 and installed Rust 1.97.1 for the wasm target. A final alert-wording clarification was subsequently covered by the passing host tests.
  - `cargo fmt --manifest-path tools/railway-watchdog/Cargo.toml --check`: passed.
  - `cargo clippy --locked --manifest-path tools/railway-watchdog/Cargo.toml --all-targets -- -D warnings`: passed.
  - `cargo +1.97.1 check --locked --manifest-path tools/railway-watchdog/Cargo.toml --target wasm32-unknown-unknown`: passed.
  - `cargo +1.97.1 clippy --locked --manifest-path tools/railway-watchdog/Cargo.toml --target wasm32-unknown-unknown -- -D warnings`: passed.
  - `node --check tools/railway-watchdog/tests/mock.mjs`, `bash -n tools/railway-watchdog/tests/smoke.sh`, conflict-marker scan and `git diff --check`: passed.
- Release limitations: local checks only; no full repository suite, staging, commit, push, PR edits, merge, deployment, provisioning or enablement. Existing staged event files were preserved. Watchdog remains off; production rollout checks remain with the release owner.
