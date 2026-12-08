time: [12:00] [07-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-367-truncated-service-inventory]
issue: [367]
type: [fix] [watchdog]
area: [railway-watchdog]

Conflict resolution against main. Kept main's `BillingRead`, pause, lease and read-failure-streak work and this
PR's paginated inventory, `View.truncated`, `Inputs.truncated`, `incomplete_views` and `truncation_noted`.
A truncated or empty inventory still counts as a successful read, so it resets `read_fail_streak`. A paused
tick treats a truncated inventory like a missing environment and does not close an incident. The smoke
truncation scenario runs before the unarmed-token scenario, since that one stops the dev server.
