time: [09:00] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [claude/issue-452-sound-operator-session-gate]
issue: [452]
type: [merge-resolution]
area: [campaign-hub-backend]

Outcome: Resolved merge conflicts with main in `campaign_manager/blueprints/sound_assignments.py`, `campaign_manager/utils/hub_auth.py` and `tests/backend/test_sound_operator_session.py`. Main had already landed the operator login/session/logout endpoints, the blueprint operator-session and CSRF gate on every proxy route, `Cache-Control: no-store`, and write-key delegation from an operator session (#450, #454, #457, #458). Those implementations and their tests cover everything this PR added, so main's versions were kept in full and this PR's duplicate gate, error codes and tests were dropped.

Verification: `python -m pytest -q tests/backend/test_sound_operator_session.py tests/backend/test_hub_write_gate.py tests/backend/test_staff_access.py`
