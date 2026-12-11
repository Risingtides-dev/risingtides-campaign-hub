time: [13:00] [11-12-26] UTC
agent: [codex on studio (claude-code/claude-sonnet-4-6)]
worktree: [claude/nice-archimedes-gyptqn]
issue: [484]
type: [docs]
area: [campaign-hub-backend]

Outcome: reconciled Sound Assignments proxy authentication spec (issue #484, part of #390) against origin/main. All implementation — operator_gate, login/session/logout routes, CSRF enforcement, Hub write-key delegation, PostgreSQL-backed login limiter, and Flask session cookie hardening — was already present and all tests pass (119 passed, 2 PostgreSQL-only skipped). Added missing operational documentation to AGENTS.md: a new Local Contracts bullet covering provisioning (SOUND_ASSIGNMENTS_OPERATOR_PASSWORD, CONTENT_LAB_HUB_API_KEY, CONTENT_LAB_URL, SECRET_KEY), same-origin hosting rationale (SPA and API share the Railway origin so cross-origin requests are refused at the Origin/Sec-Fetch-Site gate), trusted-proxy configuration (SOUND_OPERATOR_TRUSTED_PROXY_CIDRS required in production so the limiter can resolve the real client address from X-Forwarded-For), and safe rollback procedure (unset or shorten SOUND_ASSIGNMENTS_OPERATOR_PASSWORD to 503 all operator routes without affecting service-key callers). Added a focused Verification entry for the Sound Assignments auth test suite.

Verification: `python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py tests/backend/test_sound_operator_limiter.py tests/backend/test_security_fix_1112_payout_routes.py tests/backend/test_staff_access.py tests/backend/test_session_cookie_hardening.py` (119 passed, 2 PostgreSQL-only skipped).

Limits: Railway provisioning (env var values, SOUND_OPERATOR_TRUSTED_PROXY_CIDRS CIDR range) and real browser login require a live deploy and separate observed verification; unit tests use synthetic credentials and SQLite only.
