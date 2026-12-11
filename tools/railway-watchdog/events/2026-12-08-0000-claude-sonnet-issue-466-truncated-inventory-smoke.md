time: [00:00] [08-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-4-6)]
worktree: [claude/issue-466-truncated-inventory-smoke]
issue: [466]
type: [test] [docs] [watchdog]
area: [railway-watchdog]

Part 4 of 4 for #367. Test/docs only; no Rust source changes. Adds a third watched environment (`e3`,
`extra-project/production`) to the smoke fixture with two services: `app3` (image: false) listed before
`pg3` (image: true) to exercise database-first ordering by flag rather than list position.

`tests/mock.mjs`: adds `truncatedEnvs: []` to world (a list of env ids whose `serviceInstances` connection
reports `hasNextPage: true`); adds the `e3` env and `app3`/`pg3` services; rewrites `projects()` to
include `pageInfo` on all three connection levels (projects, environments, serviceInstances). Without
`pageInfo` on these connections, `has_next_page()` from PR #393 returns `None` on every inventory read,
which the guard treats as truncated — breaking all existing smoke tests after PR #393 merges.

`tests/smoke.sh`: adds `{"env":"e3"}` to `WATCH`; adds a new section "truncated inventory: guard blocks
recovery until view is complete" covering: (1) normal outage opens an incident and restores the database
first; (2) a tick with `truncatedEnvs: ["e3"]` takes no calls and leaves the incident open; (3) once the
view is complete again the app service is restored and the incident closes.

`README.md`: new "Truncated inventory guard" section documenting the zero-action rule, the three-tick
alert, incident non-closure on partial views, and the interaction with database-first ordering.

`AGENTS.md`: adds a Local Contracts line summarizing the truncated/absent view behavior and the three-tick
alert cadence.

PR is kept as a draft: the new smoke section depends on `View.truncated`, the decide guard, and project
pagination from PR #393, which must be merged into main before this branch can pass CI.
