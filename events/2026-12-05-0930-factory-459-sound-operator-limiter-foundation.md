# Sound operator login limiter — foundation verification (issue #459)

time: [10:40] [05-12-26] UTC (review verification)
agent: [codex (codex)]
worktree: [/Users/rt-studio-mac/factory/worktrees/Risingtides-dev/risingtides-campaign-hub/462-bc1fea]
branch: [claude/nice-archimedes-yg5n5e]
issue: [459]
type: [verification]
area: [campaign-hub-backend]

Initial record author: claude (claude-sonnet-4-6); initial verification worktree unknown.

Issue #459 is Part 1 of 2 (split from #447) requesting `SoundOperatorLoginState`,
`_operator_password`, `_operator_source_key`, and `_check_operator_login` plus the
`tests/backend/test_sound_operator_limiter.py` test suite.

Base check: origin/main at 35edc8a already contains all four pieces from PR #447.
Outcome: no code was added or changed. Existing coverage verified:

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

Verification: the initial record reported 26 passed, 2 skipped. Re-running
`python -m pytest -q tests/backend/test_sound_operator_limiter.py tests/backend/test_sound_assignments_auth.py`
in the worktree above yielded 24 passed, 2 skipped, and 2 failed because the
sandbox refused the redirect tests' loopback socket binds (`PermissionError`).
Re-running with `-k 'not test_redirect_cannot_forward_configured_key_to_another_origin'`
yielded 24 passed, 2 skipped, 2 deselected. The model, helpers, and two test files
are unchanged from base `35edc8a` (checked with `git diff --exit-code`).

Limits: the redirect tests need a runner that permits loopback sockets, and the
two PostgreSQL concurrency tests require `TEST_POSTGRES_DATABASE_URL` pointing to
a disposable DB. Nothing deployed.
