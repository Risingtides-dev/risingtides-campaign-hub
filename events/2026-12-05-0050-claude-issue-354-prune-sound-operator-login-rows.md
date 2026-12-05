# Event: Resolve sound operator login janitor conflict for PR #359

- **Time** 2026-12-05 00:50 UTC
- **Agent** codex (codex) on studio
- **Worktree** risingtides-campaign-hub-359-d2a449, factory attempt 2
- **Type** Conflict resolution
- **Area** Sound Assignments blueprint and janitor tests

Kept main's login limiter and the PR's scheduled cleanup. Consolidated the shared imports and added a regression test that verifies cleanup leaves SQLite login state intact.

The focused run below passed 25 tests on Python 3.13. Four PostgreSQL cases skipped because `initdb` could not allocate shared memory in the sandbox. An earlier run encountered two loopback redirect case failures at socket bind with `Operation not permitted`, so the focused rerun deselected them. PostgreSQL cleanup and real HTTP redirects remain unverified in this worktree.

```sh
python -m pytest -q -p no:cacheprovider tests/backend/test_sound*.py tests/test_scheduler_campaign_refresh_toggle.py -k 'not test_redirect_cannot_forward_configured_key_to_another_origin'
```
