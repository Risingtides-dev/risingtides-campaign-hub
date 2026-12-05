time: [02:00] [06-12-26] UTC
agent: [claude-code (claude-sonnet-4-6)]
worktree: [claude/issue-418-operator-gate-reads]
issue: [418]
type: [security] [auth]
area: [campaign-hub-backend]

Outcome: replaced `sound_assignments_bp.before_request(guard_mutating_methods)` with a new `_require_operator_or_server_key` hook that gates all methods (reads and writes) on the Sound Assignments blueprint. The hook returns 503 when `HUB_WRITE_KEY` is absent or shorter than `MIN_KEY_LENGTH`, passes through on a valid `X-Hub-Write-Key` match, and returns 401 otherwise. The `guard_mutating_methods` import is removed; `configured_key` and `MIN_KEY_LENGTH` are imported instead. `TestSafeMethodsUnguarded.test_sound_assignments_get` renamed to `test_sound_assignments_get_is_operator_gated` with assertion flipped to `== 401`.

Verification: `python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_security_fix_1112_payout_routes.py tests/backend/test_sound_operator_limiter.py` — all passed, two PostgreSQL limiter cases skipped (no `TEST_POSTGRES_DATABASE_URL`).

Limits: no live upstream proxy call or key rotation was made. Not merged or deployed. Browser access to Sound Assignments remains closed until the operator login session part lands.
