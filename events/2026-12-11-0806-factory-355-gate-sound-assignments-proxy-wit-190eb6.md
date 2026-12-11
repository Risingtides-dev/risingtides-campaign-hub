time: [08:06] [11-12-26] UTC
agent: [codex]
worktree: [factory/355-gate-sound-assignments-proxy-wit-190eb6]
issue: [355]
type: [security]
area: [campaign-hub-backend]

Outcome: completed the remaining operator-gate requirements on top of the existing login/session/logout, CSRF and cookie implementation. Every Sound Assignments route now fails closed when the stripped Hub key is absent or shorter than 32 characters, including reads and auth routes with a live session. Same-origin fetch metadata can establish origin only when Origin is absent; conflicting metadata is refused, and Railway never accepts HTTP Origin even in testing. Expanded focused tests for these cases, cookies without CSRF state and explicit service-key reads/writes without operator settings. Updated AGENTS.md with same-origin hosting, credential provisioning and rollback notes.

Verification: with the scratch Python 3.11 environment on PATH, `python -m pytest -q tests/backend/test_sound_assignments_auth.py tests/backend/test_sound_operator_session.py` — 57 passed. `git diff --check` passed. Backend CI has no formatter or lint step; no dependencies or workflows changed. The patch stays below 400 lines.

Release limitations: no production credentials, trusted proxy configuration, database storage or deployment verified or changed. Provision these before enabling browser access; retain service credentials during rollback.
