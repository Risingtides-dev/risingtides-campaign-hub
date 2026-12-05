time: [07:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/452-require-operator-session-and-csr-1aa0e9]
issue: [452]
type: [feature]
area: [campaign-hub-backend]

Outcome: the operator session gate (503/401/403 session, Origin and CSRF checks) already landed with #450 as `operator_gate`, so it was left as is. This change adds the missing piece: in `install_write_gate`, a Sound Assignments request with no `X-Hub-Write-Key` header and a live `sound_operator` session gets the configured Hub key (32+ characters) for the write gate only. It sets `g.hub_operator_delegated`, and `_service_key_presented` ignores a delegated key, so the operator gate still demands the session, same Origin and a matching `X-CSRF-Token`; the lent key can never skip CSRF. Explicit headers are never replaced, and other blueprints get no delegation. Added six tests to `tests/backend/test_sound_operator_session.py` (no staff session, write gate on).

Verification: `python -m pytest -q tests/backend/test_sound_operator_session.py tests/backend/test_hub_write_gate.py tests/backend/test_staff_access.py tests/backend/test_sound_assignments_auth.py` (113 passed).

Limits: the issue's "unconfigured operator falls back to the write key" was not adopted; the documented contract (503 `sound_operator_unconfigured` on every route unless a valid service key is sent) is unchanged. Nothing deployed.
