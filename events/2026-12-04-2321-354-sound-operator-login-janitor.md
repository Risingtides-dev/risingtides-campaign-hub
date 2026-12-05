# Event: Sound operator login janitor (issue #354)

- **Time:** 2026-12-04 23:21 UTC
- **Agent:** claude (claude/issue-354-prune-sound-operator-login-rows)
- **Type:** feature / scheduled maintenance
- **Area:** campaign_manager/blueprints/sound_assignments.py, campaign_manager/services/scheduler.py

## Summary

Added `prune_sound_operator_login_state()` to `sound_assignments.py` and
`run_sound_operator_login_janitor()` to `scheduler.py`, registered as a 5-minute
interval job (`sound_operator_login_janitor`). Cleans up `sound_operator_login_state`
rows older than 24 hours in bounded batches of 500 using `FOR UPDATE SKIP LOCKED`.

Also added `SoundOperatorLoginState` SQLAlchemy model (dependency from Part 1,
PR #273, not yet merged to main).

## Verification

- `python -m pytest -q tests/test_scheduler_campaign_refresh_toggle.py` passes
- `python -m pytest -q tests/backend/test_sound_operator_postgres.py` skipped without `TEST_POSTGRES_DATABASE_URL`

## Release limitations

- Cleanup only runs when `SCHEDULER_ENABLED=true` and PostgreSQL is active.
- No schema migration needed; `SoundOperatorLoginState.__table__.create(checkfirst=True)`
  is called at app startup via `db.init`.
