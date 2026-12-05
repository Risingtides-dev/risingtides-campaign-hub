time: [03:48] [05-12-26] EST
agent: [codex (codex)] [local]
worktree: [factory/444-add-operator-login-logout-and-se-c299df]
type: [bug report]
area: [testing]

Outcome: reproduced the seven CI failures from PR #450. The read-gate sentinel helper replaced handlers but still ran the new Sound Assignments blueprint guard. Isolated that guard on sentinel test apps while preserving the full route inventory and app-wide staff/Hub hooks. Added a real session-route regression with the read gate enabled: missing operator configuration still returns 503 even with the Hub key, and configured anonymous requests return no token with no-store, with or without the key. Production authentication is unchanged.

Verification: `/Users/risingtidesdev/dev/risingtides-campaign-hub/.venv/bin/python -m pytest -q tests/backend/test_hub_read_gate.py tests/backend/test_sound_operator_session.py tests/backend/test_sound_assignments_auth.py -k 'not test_redirect_cannot_forward_configured_key_to_another_origin'` passed (55 passed, 2 deselected). The initial run without the filter passed those 55 tests but the two existing loopback redirect cases failed because this sandbox denies socket.bind with PermissionError; those tests remain unchanged for CI. `git diff --check` passed. Backend CI defines no Python formatter or lint step; dependencies and workflows are unchanged.

Devlog: root and events/ AGENTS.md contracts and child indexes remain current; this test isolation fix changes no runtime contract or repository structure. Added only this new event file. No push, PR edit, merge, deployment or live verification performed.
