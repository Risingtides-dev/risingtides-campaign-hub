# Watchdog incomplete-inventory incident policy (#479)

- Time: 2026-12-11 06:45 UTC
- Agent: ocean-codex (Ocean openai-codex/gpt-6.1-sol), rt-server-2
- Worktree: `479-d3dd04`; branch `factory/479-keep-watchdog-incidents-open-for-d3dd04`
- Type: focused fix; area: `tools/railway-watchdog`
- Outcome: passed existing missing-environment evidence into decisions without changing
  collection or pagination. Missing environments prevent incident closure while allowing
  billing-gated, database-first recovery elsewhere. Empty/truncated decisions preserve
  recovery state; truncated decisions also preserve read failures. Empty, missing and
  truncated views now share one persisted inventory alert gate, with an inventory-specific
  opening title. Complete views reset the gate but still require healthy services to close.
- Tests: mixed sequences, incident identity, persisted defaults/aliases and round trips,
  paused equality, empty/direct-truncated preservation, billing/database ordering,
  complete-but-unhealthy retention and healthy closure. Updated the smoke preservation
  comparison to exclude the newly incremented inventory counter; README policy updated.
- Verification (in `tools/railway-watchdog`): `cargo fmt --check` passed;
  `cargo test --locked` passed (63 passed, 1 ignored read-only snapshot test);
  `cargo clippy --locked --all-targets -- -D warnings` passed;
  `cargo check --locked --target wasm32-unknown-unknown` passed;
  `cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings` passed;
  `bash -n tests/smoke.sh` passed. Fake-only smoke execution blocked because `wrangler`
  and `worker-build` are absent from PATH. `git diff --check` passed.
- Release limitations: no production credentials, provisioning, deployment, enablement,
  workflow changes or external writes. Watchdog stays off; release approvals remain with Eric.
