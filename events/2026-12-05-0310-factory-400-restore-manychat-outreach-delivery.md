time: [03:10] [05-12-26] EST
agent: [ocean-claude] [claude-sonnet-4-6]
worktree: [claude/nice-archimedes-4sby84]
type: [feature]
area: [backend, tests]

Restored guarded ManyChat outreach delivery and verified admission semantics.

- Added `POST /api/campaign/<slug>/outreach/send` as `send_outreach` in `campaign_manager/blueprints/outreach.py`. Fails closed with HTTP 503 (`{"ok": false, "error": "Outreach delivery is not configured", ...}`) when `MANYCHAT_API_KEY` is missing, blank, whitespace-only, or non-string — before any DB access. For each draft whose network-creator entry has a nonempty `manychat_subscriber_id`: claims atomically via `claim_outreach_delivery` (draft → sending with personalized text), dispatches a ManyChat `sendContent` POST, and settles via `finish_outreach_delivery`. HTTP 200 `{"status": "success"}` → sent; other 200 bodies and malformed JSON → unknown with reconcile message; non-200 → unknown with status code; request exceptions → unknown with reconcile message. `sending`/`unknown` rows are never retried. Raw provider bodies and exception text are excluded from logs and responses.
- Added `tests/backend/test_outreach_admission.py` (10 cases): committed state at provider entry, stale snapshot losing claim, repeated sends on sending/unknown rows, connection error, non-200, non-success body, malformed JSON, worker loss, and no-subscriber-id skip.
- Extended `tests/backend/test_outreach_truth.py`: four invalid key inputs (None/blank/whitespace/non-string), exact 503 shape, confirmed and unconfirmed 200 bodies, rate formatting for 125.75 / 125.00 / 50.00 / 0.50.
- Updated `tests/backend/test_outreach_send.py`: removed obsolete assertion that `/send` returns 404/405; renamed test to `test_webhook_route_is_gone`; webhook retirement assertion preserved.
- Added ManyChat delivery Local Contract and verification command to `AGENTS.md`.

Release checks (must be done before enabling delivery):
1. Verify `scripts/migrations/add_outreach_platform.sql` from #314 has been applied to production.
2. Set `MANYCHAT_API_KEY` on Railway and confirm env-to-Flask forwarding is wired; without it every `/send` returns 503.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py` — all pass.
