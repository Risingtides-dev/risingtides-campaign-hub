time: [00:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/406-schedule-shared-crm-campaign-syn-5d34e7]
issue: [406]
type: [feature] [scheduler]
area: [campaign-hub-backend]

Outcome: the manual CRM sync body in `blueprints/webhooks.py` is now the top-level `sync_crm_campaigns(scheduled=False)`, returning the same result dict; `POST /api/webhooks/notion/sync` keeps its DB check and JSON/status contract. New `run_notion_crm_sync` in `services/scheduler.py` skips without `NOTION_API_KEY` or active storage, runs it in scheduled mode and logs counts only. `init_scheduler` registers a distinct one-minute `notion_crm_sync` job (replace_existing, coalesce, one instance, 60 s misfire grace, first run after one interval), unaffected by the campaign scraping toggle and the Master Pages `notion_sync` job. Scheduled mode rotates through at most 20 linked pages per tick and starts no read after 30 s, advancing past unreadable pages; manual sync still walks every linked page. Contract documented in root AGENTS.md.

Verification: `python -m pytest -q tests/backend/test_blueprints_webhooks.py tests/test_scheduler_campaign_refresh_toggle.py tests/backend/test_services_notion.py tests/backend/test_campaign_niche_refresh.py` (94 passed).

Limits: no live Notion call or CRM write was made. Not merged or deployed; production one-minute cadence is a post-deploy check. The rotation cursor is per process.
