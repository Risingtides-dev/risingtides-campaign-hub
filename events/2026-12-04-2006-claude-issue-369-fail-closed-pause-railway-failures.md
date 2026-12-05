time: [20:06] [2026-12-04] EST
agent: [codex]
worktree: [372-5c35dd] [claude/issue-369-fail-closed-pause-railway-failures]
issue: [369] [PR 372]
type: [review fix]
area: [railway-watchdog]

The watchdog treats a failed pause-key read as paused and alerts once on the fifth consecutive configuration or Railway inventory read failure. A missing Railway token now returns before either configuration check, preserving the streak. The smoke test restores the mock services and verifies incident closure before forcing inventory failures. It also checks pause and resume actions, a single alert, streak reset, and both malformed configuration paths without a token.

Verification: restored the root event history byte-for-byte to the parent commit. `cargo test --locked` passed (24 passed, one ignored). `cargo fmt --check`, host `cargo clippy --locked --all-targets -- -D warnings`, `bash -n tests/smoke.sh`, and `git diff --check` passed. The locked WASM checks stopped at an unavailable cached dependency. The smoke run stopped at missing `worker-build`, and a loopback probe returned EPERM.

Release: Eric's rollout holds remain in effect. The worker was not deployed or enabled.
