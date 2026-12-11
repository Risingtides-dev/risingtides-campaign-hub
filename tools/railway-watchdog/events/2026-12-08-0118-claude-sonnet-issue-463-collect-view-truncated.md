time: [01:18] [08-12-26] UTC
agent: [claude-code (claude-sonnet-4-6)]
worktree: [claude/issue-463-collect-view-truncated]
issue: [463]
type: [feature] [watchdog]
area: [railway-watchdog]

Part 1 of 4 for #367. Wraps collect's (Vec<Svc>, Vec<String>) return into a pub struct View
{ services, missing, truncated }. Adds has_next_page(node, list_key) reading
<list_key>.pageInfo.hasNextPage (absent means false). Sets truncated=true when any
iterated environments or serviceInstances list has hasNextPage=true.

Callers updated mechanically: collect test asserts !view.truncated; dry_run prints truncated
field; check in lib.rs destructures View, console_warn!s when truncated, and passes
!missing.is_empty() || truncated to core::paused_tick.

Two new tests: collect_detects_serviceinstances_next_page (service still returned, truncated
true) and collect_detects_environments_next_page. No query changes (pageInfo fields come in a
later part; absent pageInfo is not truncated). Watchdog stays off.

Verification: cargo test --locked (43 passed), cargo fmt --check, cargo clippy --locked
--all-targets -D warnings, cargo check --locked --target wasm32-unknown-unknown, cargo clippy
--locked --target wasm32-unknown-unknown -D warnings — all clean.
