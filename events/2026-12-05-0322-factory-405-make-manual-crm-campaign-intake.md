time: [03:22] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/405-make-manual-crm-campaign-intake-0ead65]
issue: [405]
type: [fix] [crm-intake]
area: [campaign_manager]

Outcome: `query_new_clients` follows every Client query page (page size 100, last-edited descending, 15 s timeout, cursor validation, 200-page cap) and fails closed to no entries; niches keep None (unreadable/missing) distinct from [] and use the legacy property only when the canonical one is absent. `notion_sync` refreshes readable niches/captions only from the exactly linked row; the exact-linked-page refresh pass is unchanged. `save_campaign(create_only=True)` refuses existing slugs (`exists`) and linked CRM pages (`linked`) under the campaign-sound-url advisory lock and maps a competing insert's IntegrityError to `exists`; the sync, Notion webhook and campaign create use it and no longer replace the empty creator roster after creation. No timer added.

Verification: `python -m pytest -q tests/backend/test_services_notion.py tests/backend/test_blueprints_webhooks.py tests/backend/test_campaign_niche_refresh.py tests/backend/test_security_fix_1112_notion_webhook.py tests/backend/test_blueprints_campaigns.py::TestCampaignCreateSaveOutcomes tests/backend/test_blueprints_campaigns.py::TestCreateCampaign tests/backend/test_db.py::TestCampaignCrud` (130 passed).

Limits: races are simulated on SQLite; the PostgreSQL advisory-lock path was not run against a live database.
