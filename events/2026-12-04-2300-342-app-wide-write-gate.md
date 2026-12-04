# 2026-12-04 — App-wide Hub write gate (#342)

Agent: claude/issue-342-app-wide-write-gate (claude-sonnet-4-6)

Added `install_write_gate(app)` to `campaign_manager/utils/hub_auth.py` and
registered it as a `before_request` hook in `create_app`, right after
`creator_host.install(app)`.

Every POST/PUT/PATCH/DELETE now requires `HUB_WRITE_KEY` (32+ chars) in
`X-Hub-Write-Key`. Endpoints that authenticate themselves are exempt
(`payouts.*`, `payout_batches.*`, `slack_events.slack_events`,
`webhooks.notion_webhook`). Three sensitive reads always need the key
(`campaigns.api_paypal`, `campaigns.get_cobrand_raw`,
`slack_events.slack_debug`). `HUB_READ_KEY_REQUIRED=true` optionally extends
key enforcement to all `/api/*` reads except `/api/campaigns` and
`/api/campaigns/captions` (the control-plane Worker's credential-less reads).

`write_internal_captions` in `campaigns.py` now calls `hub_write_guard()`
directly instead of the old optional inline check.

**Merge condition:** Only after `HUB_WRITE_KEY` (32+ chars),
`NOTION_WEBHOOK_SECRET` and `SLACK_SIGNING_SECRET` are set on Railway and the
dashboard frontend sends `X-Hub-Write-Key` on writes. Otherwise every dashboard
write is refused after deploy.
