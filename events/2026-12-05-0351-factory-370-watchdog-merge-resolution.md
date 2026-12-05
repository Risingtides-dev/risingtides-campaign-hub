time: 2026-12-05 03:51 UTC
agent: codex (codex)
worktree: factory/370-8cc80e
type: fix / merge resolution
area: railway-watchdog

Outcome: resolved PR #370's conflicts using main's stricter RFC3339 deployment history selector, shared page limit, and unfiltered response validation. Preserved oldest-first mock behavior and main's extra services and uncertainty cases. Ported the PR's fractional timestamp regression to the shared parser and corrected the smoke scenario description.

Verification: no conflict markers; git diff --check, cargo fmt --check, node --check tests/mock.mjs and bash -n tests/smoke.sh passed. Locked cargo test and host/wasm lint/check were blocked by missing locked dependencies (registry DNS unavailable). Offline host-only scratch copy using cached dependencies: cargo test --offline --manifest-path .factory-scratch/host-watchdog/Cargo.toml passed (38 passed, 1 ignored); corresponding cargo clippy --offline --manifest-path .factory-scratch/host-watchdog/Cargo.toml --all-targets -- -D warnings passed. Repository dependency files unchanged.

Limits: locked build and wasm/smoke execution remain unverified. No deployment, live provider calls, or enablement.
