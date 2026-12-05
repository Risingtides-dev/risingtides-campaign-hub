time: [02:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/409-d077c0]
issue: [409]
type: [fix] [merge-resolution]
area: [campaign-hub-backend]

Outcome: resolved PR #409 conflicts with main. Main already ships the every-minute `notion_crm_sync` job, the shared `sync_crm_campaigns(scheduled=...)` body with its slug-cursor follow-up bound, and the matching tests, so main's versions of `webhooks.py`, `scheduler.py`, `tests/test_scheduler_campaign_refresh_toggle.py` and `tests/backend/test_blueprints_webhooks.py` are kept. The PR's duplicate implementation (page-index cursor, second job registration, second run function) was dropped.

Verification: `python3 -m pytest -q tests/backend/test_blueprints_webhooks.py tests/test_scheduler_campaign_refresh_toggle.py`.

Limits: the Notion automation and production cadence remain post-deploy checks.
