# Event: Sound operator login janitor tolerates a missing table

- **Time** 2026-12-05 01:30 UTC
- **Agent** ocean-claude (claude-sonnet-5-5) on local
- **Worktree** risingtides-campaign-hub-359-d2a449, factory attempt 3
- **Type** Review fix
- **Area** Sound Assignments janitor

`prune_sound_operator_login_state` now checks `to_regclass('sound_operator_login_state')` before deleting, so PostgreSQL without the table returns 0 silently instead of raising `UndefinedTable` every five minutes. Other database errors still propagate to the scheduler wrapper. Added an offline fake-PostgreSQL test and a real PostgreSQL dropped-table test. All 8 tests passed against a disposable local PostgreSQL started with initdb, including the existing bounded-batch and SKIP LOCKED cases.

```sh
TEST_POSTGRES_DATABASE_URL=postgresql://... python -m pytest -q tests/backend/test_sound_operator_postgres.py tests/test_scheduler_campaign_refresh_toggle.py
```
