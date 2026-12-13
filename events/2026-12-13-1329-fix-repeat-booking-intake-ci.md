time: [13:29] [13-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [279-91ff86]
issue: [279]
type: [fix]
area: [notion-intake]

Outcome: fixed the 5 red `TestScheduledNotionSync` backend tests. A CRM page already linked to a campaign under another title (not the base slug or a `_round_N` of it) is now skipped as `CRM row already linked` (webhook 409 `linked`) instead of treated as the same booking. A legacy campaign with no page id only gets a round sibling when the entry names a later round than the legacy row's own; otherwise the new page is refused as `already exists`, so legacy rows are not duplicated every sync. One main test that contradicted the issue (same title, different linked page, expected no campaign) now expects `b_two_round_2` while `b_two` stays untouched. Added `test_t4c_legacy_row_same_round_is_not_duplicated`.

Verification: `python -m pytest -q tests/backend/test_repeat_booking_intake.py tests/backend/test_blueprints_webhooks.py tests/backend/test_db.py tests/backend/test_blueprints_campaigns.py tests/backend/test_staff_access.py tests/backend/test_hub_write_gate.py tests/backend/test_security_fix_1112_notion_webhook.py tests/test_scheduler_campaign_refresh_toggle.py` passed.
