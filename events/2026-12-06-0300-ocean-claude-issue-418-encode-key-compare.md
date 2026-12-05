time: [03:00] [06-12-26] UTC
agent: [ocean-claude (claude-sonnet-5-5)]
worktree: [claude/issue-418-operator-gate-reads]
issue: [418]
type: [security] [auth]
area: [campaign-hub-backend]

Outcome: Codex review found `_require_operator_or_server_key` compared raw strings with `hmac.compare_digest`, which raises `TypeError` (HTTP 500) for a non-ASCII `X-Hub-Write-Key` header. The hook now calls `hub_auth.presented_key_valid()`, which encodes both operands, so such a header answers 401. Added a regression test for a non-ASCII header on GET and POST.

Verification: `python3 -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_security_fix_1112_payout_routes.py tests/backend/test_sound_operator_limiter.py`.

Limits: not merged or deployed.
