# Sound Assignments operator sessions (#355)

- **Time** 2026-12-04 20:46 EST
- **Agent** codex on studio
- **Worktree** risingtides-campaign-hub-355-a4c3ed, factory attempt 1
- **Type** Backend change
- **Area** Sound Assignments proxy

Gated proxy reads and writes on the service key or an operator session. Added login, session recovery, logout, and CSRF checks for browser writes. Documented same-origin hosting, provisioning, and rollback.

`python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py` passed all 40 tests. Six targeted write-key and limiter regressions passed.

Verification used local test clients and stubbed upstream responses. Railway configuration and the browser UI integration remain unverified.
