time: [01:20] [08-12-26] UTC
agent: [claude-code/claude-sonnet-4-6]
worktree: [claude/issue-464-watchdog-truncated-views]
issue: [464]
type: [feature] [watchdog]
area: [railway-watchdog]

Part 2 of 4 for #367 (block recovery on truncated service inventories).

Adds truncation awareness to `decide`: a Railway inventory that is empty or pagination-cut
triggers an early return with no actions, leaving tries, health_fails, restored bookkeeping
and any open incident untouched. After three consecutive bad views the watchdog reports once;
the alert does not repeat. A complete non-empty view resets the counter and flag and resumes
normal operation.

Changes:
- `core.rs`: `View` struct (prerequisite — part 1 not yet merged); `has_next_page` helper;
  `collect` returns `View` with `truncated: bool`; `TRUNCATION_ALERT_THRESHOLD = 3`;
  `incomplete_views` and `truncation_noted` added to `State`; `truncated` added to `Inputs`;
  truncation guard at top of `decide`; `run_t` test helper; eight new unit tests.
- `lib.rs`: destructures `View` from `collect`; passes `truncated` into `Inputs`;
  passes `truncated` into `paused_tick` missing-env flag.

Verified: `cargo test --locked`, `cargo fmt --check`, `cargo clippy --locked --all-targets -D warnings`,
`cargo check --locked --target wasm32-unknown-unknown`,
`cargo clippy --locked --target wasm32-unknown-unknown -D warnings`.
