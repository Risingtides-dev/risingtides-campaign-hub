time: [23:00] [04-12-26] EST
agent: [claude-sonnet-4-6]
branch: [claude/issue-340-notion-webhook-secret]
issue: [340]
type: [security] [backend] [test]
area: [webhooks] [notion]

`POST /api/webhooks/notion` now requires a shared secret. `_notion_webhook_denied()`
runs first in the view: if `NOTION_WEBHOOK_SECRET` (stripped) is unset or shorter
than 32 chars, it fails closed with 503 `notion_webhook_unconfigured`; a missing or
non-matching `X-Notion-Webhook-Secret` header returns 401 `unauthorized`. Comparison
uses `hmac.compare_digest` on UTF-8-encoded bytes.

Changes:
- `campaign_manager/blueprints/webhooks.py`: added `_notion_webhook_denied()`, called
  at the top of `notion_webhook`
- `tests/backend/test_blueprints_webhooks.py`: set `NOTION_WEBHOOK_SECRET` fixture
  and added header to all existing notion webhook test calls
- `tests/backend/test_security_fix_1112_notion_webhook.py`: new file — 9 tests
  proving rejected calls never create a campaign and never appear in
  `GET /api/campaigns?include_finished=true`
- `tests/backend/test_staff_access.py`: updated `test_browser_writes_require_same_https_origin`
  to set env var and pass header on the accepted-path call (collision fix — test
  still verifies origin enforcement, now also passes through the secret guard)
- `AGENTS.md`: added `NOTION_WEBHOOK_SECRET` contract to Local Contracts
- `CLAUDE.md`: added `NOTION_WEBHOOK_SECRET` to Railway env var table

Verification: `python -m pytest -q tests/backend/test_blueprints_webhooks.py tests/backend/test_security_fix_1112_notion_webhook.py` → 30 passed. Full backend suite → 1354 passed, 1 pre-existing skip-level, 6 skipped (Postgres-only).

Deploy note: set `NOTION_WEBHOOK_SECRET` (≥32 chars) on Railway and in the
Notion automation before merging, or the webhook returns 503.
