time: [04:23] [05-12-26] UTC
agent: [claude-code (claude-sonnet-4-6)]
worktree: [claude/issue-412-guard-manychat-delivery-before-db]
issue: [412]
type: [fix]
area: [campaign-hub-backend]

Outcome: moved the `MANYCHAT_API_KEY` guard in `send_outreach` to fire before any database access. The config lookup and 503 response now happen at the top of the handler — before `db.get_campaign_id`, `db.get_campaign`, roster reads, draft reads, claims, or provider calls — so an absent, blank, whitespace-only or non-string key returns exactly `{"ok": false, "error": "Outreach delivery is not configured", "sent": [], "errors": []}` with HTTP 503 for any slug, including unknown campaigns. AGENTS.md outreach contract updated to record the pre-database guard. `test_invalid_provider_key_disables_delivery` extended to mock `get_campaign_id`, `get_campaign`, and `get_network_creators` (asserting none are reached) and to cover both an existing slug and a nonexistent slug for all four invalid key cases (8 test cases total). Added `test_configured_key_unknown_campaign_returns_404` to verify the happy-path order: valid key passes the guard, unknown slug then returns 404.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_send_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py tests/backend/test_config_manychat_key.py` (all passed).

Limits: no live ManyChat call was made; no schema migration required; no deployment or config change required (key forwarding already in main per #407).
