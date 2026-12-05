# Railway watchdog mock conflict resolution

- Time 2026-12-04 21:19 EST
- Agent `codex`
- Worktree `368-3c7b11` on `factory/368-choose-the-last-running-railway-3c7b11`
- Type Conflict resolution
- Area Railway watchdog tests, issue #368

Kept main’s `wk` pause/resume fixture and gave `wk-old` a creation timestamp. Preserved the PR’s reversed deployment history and fractional timestamp for the app restore regression.

The in-process Node assertions verified the stopped `wk` inventory, its restore history, and the reversed app history. JavaScript and shell syntax checks, `cargo fmt --check`, the conflict marker scan, and `git diff --check` passed. The smoke test stopped at startup because `worker-build` was unavailable. Locked Clippy and wasm checks could not resolve crates.io, and offline retries lacked `chrono`.

Conflict resolution only. The watchdog rollout holds remain in effect.
