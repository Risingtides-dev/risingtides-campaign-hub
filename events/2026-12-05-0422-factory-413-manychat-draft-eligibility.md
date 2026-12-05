time: [04:22] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/413-finish-manychat-draft-eligibilit-0a9dce]
issue: [413]
type: [fix] [tests]
area: [campaign-hub-backend]

Outcome: `send_outreach` now treats whitespace-only `manychat_subscriber_id` values as absent (draft untouched, `No ManyChat subscriber ID`), reports every unconfirmed 200 body, request failure and failed settlement as `Delivery outcome unknown; reconcile before retry`, and never reports `sent` unless `finish_outreach_delivery` settled a confirmed response. Endpoint, payload, single attempt and `allow_redirects=False` are unchanged. Tests cover absent/empty/whitespace IDs, a mixed eligible/ineligible batch, reserved sending/unknown/sent rows with a stale draft snapshot, false settlement, and exact malformed/non-success 200 diagnostics without provider-text leakage.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_send_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py` (223 passed). Repo check: `campaign_manager/config.py` forwards `MANYCHAT_API_KEY` from the environment and the #314 migration file exists; production state was not inspected..

Limits: no live ManyChat call. Before rollout the release lead must confirm production has `scripts/migrations/add_outreach_platform.sql` (#314) and `MANYCHAT_API_KEY` forwarding into Flask config; neither was checked or changed here.
