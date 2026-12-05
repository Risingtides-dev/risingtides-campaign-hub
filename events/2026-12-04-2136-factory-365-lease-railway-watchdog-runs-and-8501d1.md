# Issue #365 — Resolve Railway watchdog mock conflict

- Time 2026-12-04 21:36 EST
- Agent codex
- Worktree `365-8501d1` on `factory/365-lease-railway-watchdog-runs-and-8501d1`
- Type conflict resolution
- Area `tools/railway-watchdog/tests/mock.mjs`

Kept main's timestamped deployment fixtures and the PR's delayed inventory and
overlap smoke scenario. The race service has a timestamped restore candidate so
the existing smoke assertion still expects a redeploy.

The in-process Node fixture test passed for the reversed timestamped history,
delayed inventory, and race service's previous-image redeploy. Node and shell
syntax checks and `cargo fmt --check` passed. The smoke test could not start
without `worker-build`. Locked Cargo lint and WASM checks were blocked by the
unavailable offline `chrono` dependency.

Source resolution only. The watchdog rollout holds still apply.
