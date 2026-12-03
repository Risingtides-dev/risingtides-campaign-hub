time: [21:33] [02-12-26] EST
agent: [ocean-deepseek] [deepseek-v4-pro]
worktree: [factory/304-outreach-reports-messages-sent-w-dfc593]
type: [bug-fix]
area: [backend]

send_outreach marked drafts `sent` (and stored the personalized message plus `sent_at`) whenever MANYCHAT_API_KEY was absent or blank — a fabricated delivery with no provider request. Changed `campaign_manager/blueprints/outreach.py::send_outreach` to read the key once, and when it is missing or whitespace-only return HTTP 503 with `{"ok": false, "error": "ManyChat is not configured; drafts were preserved and nothing was sent.", "sent": [], "errors": []}` before any HTTP call, leaving drafts untouched. Only a `200` from ManyChat now sets `mc_success` and transitions a draft to `sent`; the old `else: mc_success = True` no-key branch was removed. Added `tests/backend/test_outreach_send.py` covering missing config, blank config, and ordinary success with a mocked HTTP POST (no live sends). Verified with `python -m pytest -q tests/backend/test_outreach_send.py` (3 passed).
