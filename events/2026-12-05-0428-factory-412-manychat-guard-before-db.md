time: [04:28] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/412-guard-manychat-delivery-before-a-e9bfa9]
issue: [412]
type: [fix]
area: [campaign-hub-backend]

Outcome: `send_outreach` now rejects an absent, blank, whitespace-only or non-string `MANYCHAT_API_KEY` with the fixed 503 before `db.get_campaign_id` or any other database access or body parsing, so an unknown slug also gets 503 when delivery is unconfigured. With a configured key an unknown slug still returns 404. Auth, template admission and the atomic claim/settle path are unchanged. AGENTS.md outreach contract updated; release gates (#314 migration in production, env-to-Flask key forwarding) retained.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_send_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py tests/backend/test_config_manychat_key.py` (230 passed). The extended invalid-key test (4 keys x existing/missing slug, forbidding campaign, roster, draft and provider calls) failed 8 cases against the old route ordering.

Limits: mocked HTTP and test-owned SQLite only; no live ManyChat call. Full `tests/backend/` left to CI.
