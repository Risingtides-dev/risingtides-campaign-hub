time: [13:13] [13-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [279-91ff86]
issue: [279]
type: [fix]
area: [notion-intake, db]

Outcome: resolved the merge conflicts between main's CRM intake hardening (`save_campaign(create_only=True)`, `linked`/`exists` outcomes, preserve-or-clear refresh) and PR #279's repeat-booking change in `campaign_manager/blueprints/webhooks.py` and `campaign_manager/db.py`. One `save_campaign` signature now carries both `create_only` and `allow_round_sibling_sound`; `get_campaign_by_notion_page_id` is kept. `_intake_campaign` passes `create_only=True` and maps `exists` to a conflict and `linked` to a skipped `CRM row already linked`, so webhook and sync report main's codes. Test fixture in `tests/backend/test_repeat_booking_intake.py` now sends the Notion webhook secret the route requires.

Verification: `pytest -q tests/backend/test_repeat_booking_intake.py tests/backend/test_blueprints_webhooks.py tests/backend/test_db.py` -> 5 failed, 123 passed. All failures are in `test_blueprints_webhooks.py::TestScheduledNotionSync` and encode main-side expectations (already-linked page skipped or 409 `linked`; unlinked title with new page id not a round) that PR #279 intentionally changes. Open for a decision; no expectations were rewritten.

Limits: no commit, push or merge performed; conflict markers removed, git index left to AgentsWorld.
