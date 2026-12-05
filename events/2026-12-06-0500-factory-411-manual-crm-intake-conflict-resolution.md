time: [05:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/411-798dac]
issue: [405]
type: [fix]
area: [campaign-hub-backend]

Outcome: resolved merge conflicts for manual CRM intake (PR #411). Main already carried create-only saves, the `linked` result, whole-roster paginated CRM reads that fail closed on a bad cursor, and niche/caption refresh tied to the exactly linked CRM row, so main's code was kept. This PR's remaining change is that `save_campaign(create_only=True)` always takes the row lock, plus the tests for it. The pagination test now expects no entries on a missing cursor, and the webhook test expects code `linked` for an already linked CRM row.

Verification: `python -m pytest -q tests/backend/test_blueprints_campaigns.py tests/backend/test_blueprints_webhooks.py tests/backend/test_services_notion.py tests/backend/test_db.py` (190 passed).

Limits: no production variables or deployment touched.
