# Tracker email: take over a tracker claim left by a stopped process

- Time: 2026-12-23 18:25 EST
- Agent: Claude Opus 5.6 (lane aw-clients)
- Worktree: own clone, branch `fix/tracker-email-unfinished-tracker`
- Type / area: fix / client tracker email

When the Hub restarted between claiming a missing tracker and getting the
answer, `tracker_autocreate_at` stayed set and no later pass could make the
tracker, so that client's email waited for good. A claim older than 30 minutes
can now be taken over. A repeat create is safe: TidesTracker answers 409 with
the tracker it already made, and that one is used.

No campaign was in this state on 2026-12-23 (read-only check of the 8 campaigns
created since the email was switched on).

Verification: the new test fails on the old code and passes on this branch.
Not deployed.
