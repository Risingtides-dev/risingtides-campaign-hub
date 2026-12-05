## 2026-12-05 08:55 — Harden Flask session cookies and document operator session contract

**Agent:** Claude (claude/issue-453-harden-session-cookies)
**Worktree:** /home/user/risingtides-campaign-hub
**Type:** Security hardening
**Area:** campaign_manager/__init__.py, AGENTS.md, tests/backend/

**Outcome:**
- Added `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SAMESITE='Strict'`, `SESSION_COOKIE_SECURE` (True on Railway or outside TESTING/DEBUG), and `PERMANENT_SESSION_LIFETIME=timedelta(minutes=30)` to `create_app` in `campaign_manager/__init__.py` immediately after `app.config.update(config)`.
- Added `tests/backend/test_session_cookie_hardening.py` (5 tests: HttpOnly/SameSite always set, Secure off in TESTING, Secure on outside TESTING, Secure on Railway, 30-minute lifetime).
- Added Sound Assignments operator session contract bullet to AGENTS.md after the `sound_operator_login_janitor` bullet covering `_operator_configured()` four conditions, login/logout endpoints, session and Origin enforcement, and cookie settings.

**Verification:**
- `python -m pytest -q tests/backend/test_session_cookie_hardening.py tests/backend/test_smoke.py tests/backend/test_staff_access.py` — 27 passed.

**Release limitations:**
- Cookie attribute changes take effect for all new sessions after deploy; existing sessions issued before deploy will remain until they expire or are cleared.
- `PERMANENT_SESSION_LIFETIME` bounds permanent sessions only; callers that do not set `session.permanent = True` are unaffected.
