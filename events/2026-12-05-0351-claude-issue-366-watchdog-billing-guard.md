time: 2026-12-05 03:51 UTC
agent: codex (codex)
worktree: risingtides-campaign-hub-371-4f5361 (attempt 1, studio)
issue: PR #371
type: merge-conflict resolution
area: railway-watchdog

Outcome: resolved all five conflicting files. Retained main's fail-closed spending-cap parsing (missing cap field is unknown, explicit null means no configured cap), saturating billing_failures streak and saved-state name, inventory read-failure and pause behavior, lease and deployment-history changes. Integrated the PR's explicit Skipped/Known/Unknown billing outcomes, held-recovery diagnostics and streak-reset behavior. Added regressions for skipped billing when recovery is needed, fresh alert after healthy reset, persisted field compatibility, pause bookkeeping and incomplete billing responses in the local smoke scenario.

Verification: in tools/railway-watchdog, cargo fmt --check, bash -n tests/smoke.sh, node --check tests/mock.mjs, and git diff --check passed. No conflict markers remain. The exact locked cargo test and host/wasm Clippy/check commands were blocked by unavailable crates (crates.io DNS failure; offline cache lacks serde_json 1.0.151 and async-trait 0.1.92 among others). A scratch host-only manifest against byte-identical resolved Rust sources with cached dependencies passed cargo test --locked --offline --manifest-path "$TMPDIR/watchdog-host-verification/Cargo.toml" (40 passed, 1 ignored) and cargo clippy --locked --offline --manifest-path "$TMPDIR/watchdog-host-verification/Cargo.toml" --all-targets -- -D warnings. No checked-in manifest or lockfile changed.

Limits: exact-lock and wasm verification remain outstanding; wasm target and worker-build are absent, so end-to-end smoke was syntax checked only. No git staging, commit, deployment, enablement or live Railway action.
