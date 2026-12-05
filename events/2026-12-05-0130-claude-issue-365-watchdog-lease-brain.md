time: [01:30] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-365-watchdog-lease-brain]
issue: [365]
type: [fix] [watchdog]
area: [railway-watchdog]

Conflict resolution against main. Main already ships the `WatchdogBrain` Durable Object with the 90-second
tick lease (`core::lease_take` and `core::lease_held`, `/begin`, `/commit`, `/end`), the 40-second work cutoff,
the `BRAIN` binding and `v1` migration in `wrangler.toml`, the KV state mirror, and an overlap smoke
check. This change keeps main's implementation for README.md, src/core.rs, src/lib.rs, tests/mock.mjs,
tests/smoke.sh and wrangler.toml and drops the parallel PR version (token-based lease, `delay` mock flag,
second overlap scenario, duplicate `BRAIN` binding and migration), which would have defined the Durable Object twice.

Verified: `cargo fmt --check`, `cargo test --locked` (37 passed), `cargo clippy --locked --all-targets -- -D warnings`.
