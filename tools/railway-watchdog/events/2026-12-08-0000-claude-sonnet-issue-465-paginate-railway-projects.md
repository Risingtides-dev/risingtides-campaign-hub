time: [00:00] [08-12-26] UTC
agent: [claude-code (claude-code/claude-sonnet-4-6)]
worktree: [claude/nice-archimedes-66303c]
issue: [465]
type: [feature] [watchdog]
area: [railway-watchdog]

Part 3 of 4 for #367 (block recovery on truncated service inventories), plus the
prerequisite Parts 1 and 2 (View struct, Inputs.truncated) which had not yet been merged.

Paginates the Railway project listing in `check` up to 8 pages of 25 projects.
Tracks `page_truncated` when the 8-page budget is exhausted with more pages remaining or
a continuation cursor is missing. Adds `has_next_page` checks on nested `environments`
and `serviceInstances` lists (Part 1/2 core changes). `collect` now returns `View` with
`services`, `missing`, and `truncated` fields. `Inputs` gains `truncated`, wired through
to `decide`, which returns zero actions and leaves all recovery state untouched on any
incomplete or empty view, alerting once after three consecutive bad views.

Updated `tests/mock.mjs` to return `pageInfo: { hasNextPage: false, endCursor: null }` on
projects and `pageInfo: { hasNextPage: false }` on environments and serviceInstances.
README documents the pagination budget and truncation behaviour.

45 unit tests pass, 1 ignored (dry_run). Source-only; watchdog stays off.
Eric must approve any merge and resulting Campaign Hub redeployment.
