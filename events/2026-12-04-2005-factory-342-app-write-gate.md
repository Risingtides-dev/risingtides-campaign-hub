# App-wide Hub write gate

- Agent: ocean-claude (factory run risingtides-campaign-hub-342-24c9b1)
- Branch: factory/342-add-app-wide-hub-write-gate-befo-24c9b1
- Issue: Risingtides-dev/risingtides-campaign-hub#342 (part of #282)

Added `hub_auth.install_write_gate(app)`, called in `create_app` right after `creator_host.install`. Every POST/PUT/PATCH/DELETE needs `X-Hub-Write-Key` except the self-authenticated payout, Slack events and Notion webhook endpoints (plus `staff_auth.`, the team-password sign-in, which the reference diff predates). `api_paypal`, `get_cobrand_raw` and `slack_debug` need the key on GET. `HUB_READ_KEY_REQUIRED=true` gates the remaining `/api/*` reads except `/api/campaigns` and `/api/campaigns/captions`. `write_internal_captions` now uses `hub_write_guard()`, so its key is mandatory.

Tests updated for the key (campaigns, webhooks, migrate, niche refresh, tracker rename, staff access) and a new `test_security_fix_1112_app_write_gate.py` added. Deploy last: set `HUB_WRITE_KEY` (32+ chars), `NOTION_WEBHOOK_SECRET` and `SLACK_SIGNING_SECRET` on Railway first, and ship the dashboard change that sends `X-Hub-Write-Key`, or dashboard writes are refused.
