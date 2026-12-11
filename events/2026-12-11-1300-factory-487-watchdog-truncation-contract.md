time: [13:00] [11-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/487-fix-the-stale-truncation-contrac-efb15c]
issue: [487]
type: [docs]
area: [railway-watchdog]

Outcome: rewrote the fourth Local Contracts bullet in `tools/railway-watchdog/AGENTS.md`, which still described the pre-#483 truncation alert. It now states the shared `State.incomplete_views` counter, the `State.truncation_noted` once-per-streak flag, `incomplete_tick` and its fixed alert title, and that only a nonempty, nontruncated view with no missing watched environment resets them. Added the #482 pagination rule (`Pages::add` validates with `core::connection_valid`, cursors nonblank, unseen and JSON-encoded, eight pages of 25, a failed continuation counts one `read_fail_streak` failure and still returns `core::truncated_tick`) and the #483 rule (`Inputs.missing_env` keeps incidents open but allows billing-gated database-first recovery; `core::paused_tick` closes only when every watched environment was found and every service is up). Rollout holds and all other bullets unchanged; nothing in `src/` or `tests/` touched.

Verification: each sentence matched against `src/core.rs` (`incomplete_tick`, `truncated_tick`, `decide`, `paused_tick`, field docs), `src/lib.rs` (`Pages::add`, continuation failure handling) and the README sections on truncated views; `git diff --check` clean.

Limits: documentation only; nothing built, deployed or enabled.
