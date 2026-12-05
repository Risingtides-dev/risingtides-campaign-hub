time: [04:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/434-test-staff-slack-and-notion-endp-bd72d8]
issue: [434]
type: [test]
area: [campaign-hub-backend]

Outcome: appended `TestStaffAuthPrecedence`, `TestSlackEventsExempt` and `TestNotionWebhookExempt` (plus a `_make_sig` helper) to `tests/backend/test_hub_write_gate.py`. They show that staff login/logout, Slack events and the Notion webhook answer with their own checks, not `hub_write_unconfigured`, when `HUB_WRITE_KEY` is unset.

Verification: `python -m pytest -q tests/backend/test_hub_write_gate.py tests/backend/test_security_fix_1112_notion_webhook.py tests/backend/test_security_fix_1112_slack_signature.py` (55 passed).

Limits: tests only; no production behavior changed.
