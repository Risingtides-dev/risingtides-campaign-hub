# Railway watchdog deployment selection

- Time 2026-12-04 21:07 EST
- Agent `codex`
- Worktree `368-3c7b11` on `factory/368-choose-the-last-running-railway-3c7b11`
- Type Bug fix and regression tests
- Area Railway watchdog, issue #368

The history query requests `createdAt`. The selector compares UTC instants, skips failed builds, and accepts a full 20-row page only in newest-first order. Missing or ambiguous restore evidence uses the existing fresh-build path. The local smoke fixture returns history in reverse and expects the newest eligible Campaign Hub deployment ID, the existing fallback for a missing image, and a fresh build for a full reversed page.

Formatting, diff whitespace, JavaScript and Bash syntax, and an in-memory mock fixture check passed. The repository's locked host test and Clippy commands stopped at unavailable `serde_json` 1.0.151 archives. A temporary host-only manifest using the cached sources at the repository's locked host dependency versions passed 21 tests and Clippy. The ignored live-data dry run stayed skipped. The repository's locked wasm commands stopped at unavailable dependency archives. A temporary manifest using cached Worker 0.8.5 passed the wasm32 build, compile check, and Clippy. The full smoke test could not start because the sandbox denied loopback binding and `worker-build` was unavailable.

Draft only. Eric must approve any source merge and resulting Campaign Hub redeployment. Keep the watchdog off. Token provisioning, deployment, and enablement each require separate authorization.
