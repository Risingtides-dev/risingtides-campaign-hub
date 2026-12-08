time: [12:00] [08-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/463-watchdog-collect-returns-a-view-b751e9]
issue: [463]
type: [feature] [watchdog]
area: [railway-watchdog]

Part 1 of 4 for #367. `core::collect` now returns a `View { services, missing, truncated }` instead of a
tuple. `truncated` is true when a project's `environments` list, or a watched environment's
`serviceInstances` list, reports `pageInfo.hasNextPage: true`; absent `pageInfo` means not truncated.
New helper `has_next_page(node, list_key)`. Service order, WATCH order and `missing` semantics are unchanged.

`check` in lib.rs logs a warning when truncated and passes `!missing.is_empty() || truncated` to
`core::paused_tick`, so a paused tick never closes an incident on a partial inventory. `decide` and
`services_query` are not changed yet (the query does not request `pageInfo` until a later part). The dry run
prints `truncated: ...`. Source only: the watchdog stays off, no deployment or token changes.

Tests: the existing collect fixture asserts `!view.truncated`; new `collect_detects_serviceinstances_next_page`
and `collect_detects_environments_next_page`.
