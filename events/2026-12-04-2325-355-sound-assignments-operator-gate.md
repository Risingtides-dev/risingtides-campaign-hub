---
time: 2026-12-04T23:25Z
agent: claude-code
branch: claude/issue-355-sound-assignments-operator-gate
type: feature
area: sound-assignments-auth
outcome: implemented
verification: python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py (38 passed)
release_limitations: requires HUB_WRITE_KEY, SOUND_ASSIGNMENTS_OPERATOR_PASSWORD (≥32 chars, distinct from HUB_WRITE_KEY), CONTENT_LAB_HUB_API_KEY set in production before browser access is usable; service-to-service callers only need HUB_WRITE_KEY and X-Hub-Write-Key unchanged
---

Gate Sound Assignments proxy with operator session and CSRF (#355).

Adds a `before_request` guard to `sound_assignments_bp`: 503 when
`HUB_WRITE_KEY` is unset; `X-Hub-Write-Key` matching that key preserves the
existing service contract with no session requirement; browser callers require
a complete operator config (password ≥32 chars, distinct from write key,
`CONTENT_LAB_HUB_API_KEY` set, non-blank `SECRET_KEY` outside TESTING) and
an authenticated session carrying `sound_operator` + `sound_csrf`; non-safe
mutations additionally require same-origin enforcement and a matching
`X-CSRF-Token` (403 otherwise).

Adds `POST /api/sound-assignments/login`, `GET /session`, `POST /logout`.
Adds `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SAMESITE=Strict`,
`SESSION_COOKIE_SECURE` (outside TESTING/DEBUG or on Railway), and
`PERMANENT_SESSION_LIFETIME=30 min` to the app factory.
