time: [07:30] [05-12-26] UTC
agent: [claude-code (claude-sonnet-4-6)]
worktree: [claude/nice-archimedes-ychdiy]
issue: [440]
type: [security]
area: [campaign-hub-backend]

Outcome: verified and packaged the read-gate implementation from prior factory work (issue #422 / #429 split). `hub_auth.install_read_gate` (registered after staff access) always requires the Hub key on `GET`/`HEAD` for `campaigns.api_paypal`, `campaigns.get_cobrand_raw`, and `slack_events.slack_debug`; `HUB_READ_KEY_REQUIRED=1` extends coverage to other `/api/*` reads except the exact Worker paths and own-auth endpoints. `install_read_gate` and `install_write_gate` are both registered in `create_app` after `staff_access.install`. AGENTS.md local-contract line is present.

Verification: `python -m pytest -q tests/backend/test_hub_read_gate.py tests/backend/test_staff_access.py` — 38 passed.

Limits: not merged or deployed; production `HUB_WRITE_KEY` and keyed callers for all three gated reads remain unverified before release.
