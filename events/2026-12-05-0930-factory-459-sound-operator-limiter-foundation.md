# Sound operator login limiter — foundation verification (issue #459)

Agent: claude (claude-sonnet-4-6), branch claude/nice-archimedes-yg5n5e.

Issue #459 is Part 1 of 2 (split from #447) requesting `SoundOperatorLoginState`,
`_operator_password`, `_operator_source_key`, and `_check_operator_login` plus the
`tests/backend/test_sound_operator_limiter.py` test suite.

Base check: origin/main at 35edc8a already contains all four pieces from PR #447.
No code was added or changed. Existing coverage verified:

- `SoundOperatorLoginState` in `campaign_manager/models.py`: `source_key String(64)`
  primary key, non-null BigInteger `window_started_at`/`locked_until`, Integer
  `failed_count` default 0, index on `window_started_at`.
- All three helpers present in `campaign_manager/blueprints/sound_assignments.py`
  with the full 300-second failure window, tenth-failure lockout, constant-time
  comparison, `_MAX_OPERATOR_LOGIN_SOURCES = 10_000` advisory-lock cap, and
  PostgreSQL-only serialized inserts.
- Test suite (226 lines) covers success, invalid attempts, tenth-failure lockout,
  window recovery, source isolation, trusted-proxy validation, unavailable identity,
  storage cap, and PostgreSQL concurrency (advisory lock serialization and cap race).

Verification: `python -m pytest -q tests/backend/test_sound_operator_limiter.py tests/backend/test_sound_assignments_auth.py` — 26 passed, 2 skipped (PostgreSQL concurrency; set `TEST_POSTGRES_DATABASE_URL` to run against a disposable DB).
