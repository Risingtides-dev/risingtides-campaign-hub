# Event: Automatic Notion CRM campaign intake (#257)

- **Time** 2026-12-05 03:10 UTC
- **Agent** codex (codex) on studio
- **Worktree** risingtides-campaign-hub-257-c375ea, factory attempt 1
- **Type** Feature
- **Area** CRM sync and scheduler

Registered a separate minute-interval CRM job with coalescing and a single concurrent scheduled instance. Extracted the manual sync's import and refresh logic so the timer uses the same path. Client queries follow pagination. Scheduled linked-page refreshes rotate through a bounded batch to prioritize intake, while manual sync still walks the complete roster. Missing CRM properties preserve stored text and categories. The creation paths refuse concurrent duplicate slugs and already-linked CRM IDs, and a new database campaign starts with an empty creator roster without a destructive creator replacement.

Verified the job registration, automatic creation and repeated tick behavior, posting-caption visibility, linked-page refresh rotation, explicit empty properties, duplicate/conflict handling, and the existing creation and webhook contracts against disposable SQLite and mocked Notion requests.

```sh
python -m pytest -q tests/backend/test_blueprints_webhooks.py tests/backend/test_services_notion.py tests/backend/test_campaign_niche_refresh.py tests/backend/test_security_fix_1112_notion_webhook.py tests/backend/test_blueprints_campaigns.py::TestCampaignCreateSaveOutcomes tests/backend/test_blueprints_campaigns.py::TestCreateCampaign tests/backend/test_db.py::TestCampaignCrud tests/test_scheduler_campaign_refresh_toggle.py
```

135 passed (4.15 seconds). The focused Python run used the cached runtime dependencies and pytest; pytest-flask and pytest-cov were unavailable locally. `git diff --check` passed. Production Notion timing and the PostgreSQL concurrency path remain unverified until deployment. No external Notion automation was configured.
