time: [05:30] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/421-make-internal-caption-writes-fai-7847e5]
issue: [421]
type: [fix] [security]
area: [campaign-hub-backend]

Outcome: `PUT /api/campaign/<slug>/internal-captions` now authenticates with `hub_write_guard()` before body parsing, CRM writes or database updates. Absent or short key configuration answers 503, missing or wrong keys 401, repeated failures 429. Validation, 409 expected-value conflicts, CRM-first ordering and the success shape are unchanged. AGENTS.md contract and tests updated.

Verification: `python -m pytest -q tests/backend/test_campaign_niche_refresh.py tests/backend/test_security_fix_1112_payout_routes.py`.

Limits: before release, confirm the posting-control-plane caller holds the configured strong key through a secure server-side credential path. Production variables are not changed here.
