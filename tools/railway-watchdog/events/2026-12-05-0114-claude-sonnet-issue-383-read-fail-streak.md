time: [01:14] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-383-watchdog-read-fail-streak]
issue: [383]
type: [feature] [watchdog]
area: [railway-watchdog]

Conflict resolution against main. Main (#391) already counts consecutive inventory, `WORKSPACE_ID` and
`WATCH` read failures in `State.read_failures` through `core::record_read_failure`, alerts once at five,
resets on a successful read, and leaves a missing `RAILWAY_TOKEN` unarmed and uncounted. This change
keeps that implementation and drops the parallel `read_fail_streak` field, `State::record_read_failure`
method, alert text, `failRailway` mock flag and duplicate smoke scenario.

What this change keeps: unit tests for legacy-state defaulting of `read_failures`, reuse of an open
incident (Comment, not a second Open) when the fifth failure arrives, and preservation of tries, health
counters and restored services across failures; and the README summary of the five-tick alert in the
numbered behavior list.
