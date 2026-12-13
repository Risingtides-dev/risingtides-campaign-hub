time: [13:45] [13-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [279-91ff86]
issue: [279]
type: [fix]
area: [notion-intake]

Outcome: addressed two Codex findings on repeat-booking intake. CRM page ids now compare by UUID identity: `db.normalize_notion_page_id` stores UUIDs lowercase and hyphenated, and lookups plus the locked create-only check match stored rows in either hyphenated or compact form, so a compact webhook id and the hyphenated CRM id cannot create two campaigns. `db.round_slug` adds a 12-character SHA-256 digest of the full base when it has to trim, so two long bases that differ past the cut keep separate round slugs and round families, and one family cannot reuse the other's sound.

Verification: `python -m pytest -q tests/backend/test_repeat_booking_intake.py tests/backend/test_blueprints_webhooks.py` (81 passed) and every backend test file mentioning `notion_page_id` plus `tests/backend/test_db.py` (273 passed).
