time: [03:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/422-gate-sensitive-hub-reads-and-add-0e4310]
issue: [422]
type: [security]
area: [campaign-hub-backend]

Outcome: added `install_read_gate` to `hub_auth.py`, registered after staff access. PayPal lookup, raw Cobrand and Slack debug reads always require the Hub key; `HUB_READ_KEY_REQUIRED` (default off) extends it to other `/api/*` reads except the exact Worker paths and own-auth endpoints. Policy and release condition are in `docs/staff-access.md`.

Verification: `python -m pytest -q tests/backend/test_hub_read_gate.py tests/backend/test_staff_access.py` and `python -m pytest -q tests/backend` (1654 passed, 11 skipped).

Limits: not merged or deployed; the SPA payout-email lookup needs a keyed server-side caller before the gate is released; production `HUB_WRITE_KEY` delivery is unverified.
