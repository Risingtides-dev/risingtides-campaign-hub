_________________________________________________________________________________
time: [23:22] [12-04-26] UTC
agent: [claude] [sonnet-4-6]
branch: [claude/issue-351-outreach-send-admission-truth]
type: [feature]: Outreach send admission truthfulness and draft preservation without provider key
area: [backend], [frontend], [tests]

Ports the `send_outreach` provider-call contract from PR #322 (commits b49fff8/77f275d) onto the current main, which had decommissioned the route in PRs #335/#336. Reinstates `POST /api/campaign/<slug>/outreach/send` with:

- **Key guard first**: reads `MANYCHAT_API_KEY` from `current_app.config` before touching any draft; a missing, blank, whitespace-only, or non-string value returns HTTP 503 `{ok:false, error:"Outreach delivery is not configured", sent:[], errors:[]}` with the draft left as-is.
- **Atomic claim before HTTP**: `db.claim_outreach_delivery(campaign_id, username, personalized)` moves draft→sending and commits the personalized message text before the outbound HTTP call. A False return (another request won the race) skips the row; `sending` rows are also skipped.
- **Honest success check**: only HTTP 200 whose response JSON is an object with `status == "success"` counts as confirmed; other 200 bodies add "Delivery acceptance was not confirmed; reconcile before retry", non-200 adds `"ManyChat API error: <code>"`, exceptions add "Delivery outcome unknown; reconcile before retry" without exposing raw exception text.
- **Finish after HTTP**: `db.finish_outreach_delivery(campaign_id, username, confirmed)` moves sending→sent (stamps `sent_at`) on success, sending→unknown otherwise. Neither `unknown` nor `sending` rows are auto-retried or returned to draft.
- **Rate as two decimals**: `{rate}` renders as `f'{rate_offered:.2f}'` (e.g. `125.75`, `50.00`).

New model states `sending` and `unknown` added to `OutreachMessage.status` comment in `models.py` and to the TypeScript union in `frontend/src/lib/types.ts`.

New tests: `tests/backend/test_outreach_truth.py` (key guard / rate formatting / success body contract) and `tests/backend/test_outreach_admission.py` (claim-before-HTTP timing, replay prevention, all unknown outcome modes, worker-loss non-retryability). Existing test `test_send_and_webhook_routes_are_gone` updated to remove the now-stale 404/405 assertion on `/send`.

AGENTS.md Local Contracts: new bullet covering the admission guarantees and the verification command.

No schema changes. This requires the `outreach_messages.platform` migration from PR #314 (`scripts/migrations/add_outreach_platform.sql`) to already be live in production before merging.
_________________________________________________________________________________
