# Unified incomplete-inventory streak and missing-env incident policy

- Agent: claude-sonnet (session claude/issue-479-missing-env-incomplete-inventory)
- Added `missing_envs: bool` to `Inputs` so `decide` knows when watched environments
  were absent from an otherwise non-truncated inventory.
- Unified the incomplete-inventory streak: truncated, empty, and missing-environment views
  all increment `state.incomplete_views` and share the threshold alert (`inventory_open_title`
  for new incidents, comment otherwise). The mixed-streak duplicate was eliminated by routing
  all truncated views through `decide` instead of the now-unreachable `truncated_tick` path
  in `lib.rs`.
- Missing-environment views fall through to health checks and billing-gated recovery for
  visible services, but never close an open incident (`all_ok` gate on `!inp.missing_envs`).
- Truncated views no longer reset `read_fail_streak`; non-truncated views (including
  missing-environment) continue to reset it.
- `lib.rs`: removed the early `truncated_tick` return; guarded health checks and billing
  reads on `!truncated && !services.is_empty()`; added `missing_envs: !missing.is_empty()`
  to the `Inputs` passed to `decide`.
- README updated: "Truncated views" section rewritten to cover all three incomplete types
  as a unified streak; "Truncated inventory guard" section updated accordingly.
- New tests: `mixed_incomplete_sequence_fires_one_alert`, `missing_env_keeps_incident_open`,
  `missing_env_allows_recovery_for_visible_services`, `truncated_decide_does_not_reset_read_fail_streak`,
  `missing_env_resets_read_fail_streak`, `missing_env_database_first_ordering`.
- Verification: `cargo fmt --check`, `cargo test --locked` (61 passed, 0 failed), clippy
  (host and wasm32-unknown-unknown) all clean.
