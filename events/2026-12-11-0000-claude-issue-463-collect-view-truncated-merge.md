time: [00:00] [11-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-463-collect-view-truncated]
issue: [463]
type: [fix] [watchdog]
area: [railway-watchdog]

Resolved merge conflicts with main in `tools/railway-watchdog/src/core.rs` and `src/lib.rs`. Main already
carries the `View { services, missing, truncated }` return from `collect`, the public `has_next_page`
helper, truncated-view handling in `decide`, and the collect truncation tests (#467, #469), so main's
versions were kept and this PR's duplicate edits dropped. Source only; the watchdog stays off.

Verification: `cargo fmt --check`, `cargo test --locked` (48 passed), `cargo clippy --locked --all-targets -- -D warnings` in tools/railway-watchdog.
