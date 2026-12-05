---
time: 2026-12-04T23:20Z
agent: ocean-glm
branch: claude/issue-355-sound-assignments-operator-gate
type: fix
area: sound-assignments-auth
outcome: implemented
verification: python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py (37 passed); tests/backend/test_staff_access.py + test_security_fix_1112_payout_routes.py (62 passed); frontend vitest src/lib/soundOperatorApi.test.ts (10 passed), eslint and tsc -b clean
release_limitations: needs the same operator env vars as #355; the page resumes a live session only after this Hub build is deployed, an older Hub still answers /session with the flag alone and the client then asks for the password again
---

Resume the Sound Assignments operator session on reload (#355, review follow-up on #362).

Codex review finding on `campaign_manager/blueprints/sound_assignments.py:259`
was correct: `GET /api/sound-assignments/session` returned only
`authenticated`, so a page reload or a second tab (valid `HttpOnly` cookie,
empty in-memory `csrfToken`) got `authenticated: true` without a token and the
client asked for the operator password again.

- `operator_session()` now returns the session's `sound_csrf` as
  `csrf_token` alongside `authenticated: true`; an anonymous session still
  returns only `{"authenticated": false}` with no `csrf_token` key. The
  response carries `Cache-Control: no-store`, because its body now depends on
  the caller's session and holds the mutation token.
- The token comes from the same signed session cookie that already gates every
  mutation, so this adds no new credential: the double-submit pattern needs a
  same-origin script to read it, and `SameSite=Strict` plus the same-origin
  check keep a cross-site page from reading it.
- `tests/backend/test_sound_operator_session.py`: extended the auth-state test
  (anonymous body has no token) and added restore-then-mutate and
  no-store/logout-clears tests. Both new backend tests fail against the
  previous handler.
- `frontend/src/lib/soundOperatorApi.test.ts`: added a reload-resume case
  proving the existing client consumes `csrf_token` from `/session` and keeps
  it when an older Hub omits it. No frontend source change was needed; that
  code was already present from #356.
