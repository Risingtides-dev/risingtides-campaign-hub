time: [07:30] [05-12-26] UTC
agent: [claude-code (claude-sonnet-4-6)]
worktree: [claude/nice-archimedes-pqf9t9]
issue: [441]
type: [security]
area: [campaign-hub-backend]

Outcome: extended `install_read_gate` in `hub_auth.py` per issue #441. Renamed `read_key_required()` to `_read_key_required()` (private); changed worker-path comparison to `request.path.rstrip("/")` so trailing slashes are tolerated; added `_READ_GATE_OWN_AUTH_EXTRAS = frozenset({"webhooks.notion_sync"})` exempt from the read gate only (write gate is unchanged). Updated `AGENTS.md` and `docs/staff-access.md` to document the Notion sync exemption and trailing-slash behaviour.

Verification: `python -m pytest -q tests/backend/test_hub_read_gate.py tests/backend/test_staff_access.py` → 38 passed, 0 failed.

Limits: not merged or deployed; `HUB_READ_KEY_REQUIRED` remains off by default; production `HUB_WRITE_KEY` delivery and caller credential rollout are pre-release checks listed in `docs/staff-access.md`.
