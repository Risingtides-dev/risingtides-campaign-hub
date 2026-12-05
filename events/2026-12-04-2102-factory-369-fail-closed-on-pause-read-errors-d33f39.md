# Railway watchdog review follow-up

- **Time** 2026-12-04 21:02 EST
- **Agent** codex on studio
- **Worktree** risingtides-campaign-hub-369-d33f39, factory attempt 2
- **Type** Review fix for issue #369 and PR #391
- **Area** tools/railway-watchdog

The worker now checks for `RAILWAY_TOKEN` before validating `WORKSPACE_ID` or `WATCH`. The local smoke test seeds a four-failure streak and checks that each invalid setting leaves saved state and mock calls unchanged when the worker is unarmed.

`cargo fmt --check`, `bash -n tests/smoke.sh` and `node --check tests/mock.mjs` passed. A temporary Rust harness ran the reviewed and corrected check branches with fake bindings. The reviewed code reached the alert threshold for each missing or malformed setting without a token. The corrected code preserved the seeded state in those cases and still counted each configuration failure with a token. In a scratch crate resolved against the local cache, `cargo test --locked` passed 22 tests with one ignored, and `cargo clippy --locked --all-targets -- -D warnings` passed.

On the repository lockfile, the locked tests and host Clippy were blocked by uncached `serde_json 1.0.151`. Both locked WASM checks were blocked by uncached `async-trait 0.1.92`. `bash tests/smoke.sh` could not start Wrangler because `worker-build` was unavailable. The sandbox also denied a loopback listener.

Fresh hosted Backend and watchdog gates remain required on the submitted head. AgentsWorld owns the workflow handoff. Eric's merge and Campaign Hub redeployment holds remain in effect. The watchdog stays off, with token provisioning, deployment and enablement each requiring separate authorization.
