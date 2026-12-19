# 2026-12-18 21:15 — Cron stops re-adding sounds the scraper pinned

Agent: Claude Code (side session). Worktree: fresh clone of main at c7566bb, branch `fix/cron-skip-pinned-sounds`. Type: fix. Area: scheduler sound discovery.

What happened: the scraper pins shared or unproven sounds in `sound_ownership.json` and strips them from campaigns every run, but the 09/15/21 cron re-added them through original-sound discovery. On 12-18 an on-hold sound (7691790338586970912) came back on one campaign and 9 wrong posts reached a client tracker.

Change: new `sound_pins` table. The scraper copies its pins into it on every `--fix` run (scraper branch `fix/sync-sound-pins-to-hub`). The refresh skips any sound pinned to another campaign, `__none__` or `__hold__` in both discovery paths. Unreadable pins mean no discovery that run, reported as a `sound_pins_unreadable` candidate.

Checks: new parametrized test (hold / none / other campaign blocked, own campaign allowed, unreadable skips) fails on the old code. Full Python suite passes. A throwaway local Postgres took the live pins file through the scraper writer and back through the Hub reader: 41 pins, 42 rows, the on-hold sound blocked for every campaign, re-runs replace rather than duplicate.

Not done: not merged or deployed; the scraper change is committed on a local branch only. Until both land, the scraper's strip step remains the only guard.
