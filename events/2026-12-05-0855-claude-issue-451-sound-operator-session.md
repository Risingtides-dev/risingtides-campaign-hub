time: [08:55] [05-12-26] UTC
agent: [claude-code/claude-sonnet-4-6]
worktree: [claude/issue-451-sound-operator-session]
issue: [451]
type: [feature]
area: [campaign-hub-backend]

Outcome: added `_SESSION_KEY = "sound_operator"` and `_CSRF_KEY = "sound_csrf"` named constants to `campaign_manager/blueprints/sound_assignments.py` and replaced all inline string literals with them. The session endpoints, WRITE_GATE_EXEMPT_ENDPOINTS entries, test file, and events entry were already merged in PR #450; this PR contributes the missing constants from the original spec.

Verification: `python -m pytest -q tests/backend/test_sound_operator_session.py tests/backend/test_hub_write_gate.py tests/backend/test_staff_access.py` → 89 passed.

Limits: constants-only refactor; no behaviour change.
