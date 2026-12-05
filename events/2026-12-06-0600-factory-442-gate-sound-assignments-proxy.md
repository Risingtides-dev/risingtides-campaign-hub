# Gate Sound Assignments proxy with the Hub service key (#442)

Agent: ocean-claude (claude-sonnet-5-5), factory run risingtides-campaign-hub-442-03aaa9.

This change was rebased onto main after #450 landed the operator login, session and CSRF
gate. That gate already refuses every `/api/sound-assignments/*` read and write that
has neither a live operator session nor a valid server-side `X-Hub-Write-Key`. So the
interim key-only guard from this PR was dropped in favour of it. What remains from
this PR: an `after_request` hook that sets `Cache-Control: no-store` on every Sound
Assignments response, refusals included; tests that check anonymous reads and writes
are refused before the upstream is called; and a test that a short `HUB_WRITE_KEY` is
never accepted as the service key. The AGENTS.md bullet records the blueprint-wide
no-store rule.

Verification: `python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py tests/backend/test_sound_operator_limiter.py tests/backend/test_security_fix_1112_payout_routes.py tests/backend/test_hub_write_gate.py` (137 passed, 2 skipped: PostgreSQL concurrency).
