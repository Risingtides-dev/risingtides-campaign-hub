# Reject incomplete Railway inventory before recovery

- Time: 2026-12-11 01:27 EST.
- Agent: codex (codex), studio; AgentsWorld attempt 2.
- Worktree: `factory/478-reject-incomplete-railway-pagina-d09fa6`.
- Type/area: watchdog inventory reader safety, issue #478.
- Base checked: HEAD and origin/main both `bb8a8f4a114a67820e2da3223a2cf50f3775e181` before edits.
- Outcome: validate every fetched connection before merging, refuse malformed/nested/over-budget pagination and blank/repeated cursors, JSON-encode cursors. Failed continuations retain only truncated evidence and count one read failure; paused reads preserve saved state. Existing missing-environment and alert policies remain unchanged.
- Verification in `tools/railway-watchdog`: `cargo fmt --check`, `cargo test --locked` (58 passed, one existing ignored replay), `cargo clippy --locked --all-targets -- -D warnings` passed. Host tests cover malformed connections/identities, cursors, budget, partial saved-state preservation, and complete database-first recovery with app listed first.
- Blocked: `cargo check --locked --target wasm32-unknown-unknown` and `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings` fail because the target is not installed. `TMPDIR="$PWD/../../.factory-scratch/tmp" bash tests/smoke.sh` cannot start: `worker-build` is absent. The mock passed a direct local Node probe of continuation failure, completion and escaped-cursor round trip; `node --check tests/mock.mjs` and `bash -n tests/smoke.sh` passed.
- Release limitations: fake secrets only; no workflow, production credential, provisioning, deployment or enablement changes. Watchdog remains off; Eric retains release approvals. End-to-end Worker execution remains unverified until the missing local prerequisites or CI run the smoke test.
