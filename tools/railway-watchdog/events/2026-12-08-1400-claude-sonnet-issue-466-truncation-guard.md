time: [14:00] [08-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-466-truncated-inventory-smoke]
issue: [466]
type: [fix] [test] [docs] [watchdog]
area: [railway-watchdog]

Codex review of #471 found the new smoke section failed on this branch: `check` only logged
`View.truncated` and still passed the partial list to `decide()`, so the stopped `app3` was
redeployed on the truncated tick. The guard from #393 is not on main, so it is included here.

`src/core.rs`: `page_complete` replaces `has_next_page` and treats an absent `pageInfo` as
truncated; `collect` also checks the projects connection. New `State.truncated_streak` and
`truncated_tick` (zero actions, state otherwise unchanged, one alert at three consecutive ticks);
`decide` resets the streak. Unit tests cover absent/true `pageInfo` at each level, the alert
cadence and state preservation.

`src/lib.rs`: `services_query` now requests `pageInfo { hasNextPage }` on all three connections
(the mock returned it regardless, so truncation was undetectable against real Railway); `check`
calls `truncated_tick` before health checks and billing when the view is truncated.

`tests/smoke.sh`: asserts the truncated streak counts and resets. README and AGENTS.md describe
the behavior as implemented (absent environments are evaluated normally; truncation is whole-view).
