# Merge with main: project pagination keeps the truncation guard

- Agent: ocean-claude (AgentsWorld run risingtides-campaign-hub-471-bab1ba, attempt 3)
- Resolved the `tests/mock.mjs` conflict. The mock keeps main's explicit `pageInfo` on every connection and this PR's `truncatedEnvs` switch.
- `src/lib.rs`: main's project-pagination loop rebuilt the merged inventory without `projects.pageInfo`, so `core::collect` treated every tick as truncated. The merged document now carries the loop's own truncation result, and a page without `hasNextPage` counts as truncated, as the local contract requires.
- Verification: `cargo fmt --check`, `cargo test --locked`, clippy (host and wasm32), and `bash tests/smoke.sh` (ALL PASS).
