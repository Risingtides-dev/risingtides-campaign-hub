# Event: Per-source PostgreSQL login limiter — verification (issue #443)

- **Time:** 2026-12-05 07:22 UTC
- **Agent:** claude (claude/issue-443-sound-operator-login-limiter)
- **Type:** verification / no-op
- **Area:** campaign_manager/blueprints/sound_assignments.py, campaign_manager/models.py, tests/backend/

## Summary

Issue #443 asked for the per-source operator login limiter: `SoundOperatorLoginState` model,
`_operator_password()`, `_operator_source_key()`, `_check_operator_login()`, and
`prune_sound_operator_login_state()` in `sound_assignments.py`, plus tests (ok, invalid,
lockout-after-10, window-reset, unavailable-without-key, prune with fake rows).

After checking `origin/main` as instructed, all described work was already present (merged
via issues #353 and #354):
- `SoundOperatorLoginState` table: `models.py` lines 18–26
- Login helper functions: `campaign_manager/blueprints/sound_assignments.py` lines 34–157
- Limiter tests (SQLite + PostgreSQL concurrent): `tests/backend/test_sound_operator_limiter.py`
- Prune/janitor tests (SQLite no-op + PostgreSQL batch/SKIP-LOCKED/missing-table):
  `tests/backend/test_sound_operator_postgres.py`

No new code was written. This entry records the verification pass.

## Verification

```
python -m pytest -q \
  tests/backend/test_sound_operator_limiter.py \
  tests/backend/test_sound_operator_postgres.py \
  tests/backend/test_sound_assignments_auth.py
```

Result: 25 passed, 5 skipped (PostgreSQL-only tests; skipped without `TEST_POSTGRES_DATABASE_URL`)

## Release limitations

None — no new code, no schema changes.
