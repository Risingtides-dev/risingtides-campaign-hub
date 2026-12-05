# 2026-12-05 — Watchdog fail-closed on KV pause-key error (issue #382)

**Agent:** claude-sonnet-4-6 (Claude Code, session https://claude.ai/code/session_01B8ZPQ24umfieeponEzLhMF)
**Branch:** claude/nice-archimedes-rx668f
**PR:** opened against main

## What changed

### `tools/railway-watchdog/src/core.rs`

Added `is_paused(kv_result: Option<Option<&str>>) -> bool`: pure function that maps the
three KV read outcomes (error, absent, present) to a pause decision. `None` (KV error) = paused
(fail closed); `Some(None)` (absent) or `Some(Some(whitespace))` = not paused; `Some(Some(v))`
where v is non-blank = paused. Independently unit-testable without the Worker runtime.

Added `actions_paused(now, services, missing, state) -> State`: pure update applied during
paused ticks. Closes an open incident (queues a `MsgKind::Close`) only when all watched services
are `Phase::Up` and no configured environments are missing. Preserves `tries`, `health_fails`,
and `restored` bookkeeping unchanged.

Added 6 unit tests: `pause_decision` (all four KV cases), `paused_tick_no_actions_on_stopped_service`,
`paused_tick_preserves_recovery_state`, `paused_tick_closes_incident_when_all_up_and_no_missing`,
`paused_tick_does_not_close_with_missing_envs`, `paused_tick_does_not_close_with_stopped_service`.

### `tools/railway-watchdog/src/lib.rs`

Replaced the inline KV-to-bool conversion with `core::is_paused()`. A KV read error now logs
`"watchdog: could not read the pause key; treating as paused"` and returns `true` from
`is_paused` (fail closed). Added `check_paused()`: queries Railway read-only (projects query
only, no health checks, no billing API, no mutations) and calls `core::actions_paused()`.
Paused ticks still drain the alert outbox via the existing `deliver()` call.

### `tools/railway-watchdog/tests/smoke.sh`

Renamed the existing "paused" section to "nonblank value suppresses all actions". Added three
new sections: blank value (whitespace-only key → worker acts normally), delete/resume (deleted
key → restoration resumes after cooldown), and incident-closure-during-pause (all services up
while paused → incident closes, no Railway mutations).

### `tools/railway-watchdog/README.md`

Added a "Pause behavior" subsection under "Pause it (planned maintenance)" documenting the
fail-closed rule, what blank/absent values mean, and what happens on a paused tick (read-only
Railway inventory, outbox draining, conditional incident close).

### `tools/railway-watchdog/AGENTS.md` (new)

Records Eric's source-merge approval, separate token provisioning requirement, and human
deployment and enablement holds.

### `AGENTS.md` (root)

Indexed `tools/railway-watchdog/AGENTS.md` in the Child devlog Index section.

## Test result

`cargo test --locked`: 23 passed, 0 failed (was 17; +6 new tests).
`cargo fmt --check`: clean.
`cargo clippy --locked --all-targets -- -D warnings`: clean.
`cargo check --locked --target wasm32-unknown-unknown`: clean.
`cargo clippy --locked --target wasm32-unknown-unknown -- -D warnings`: clean.
`bash -n tests/smoke.sh`: syntax ok. Full smoke run requires Wrangler + Node.
