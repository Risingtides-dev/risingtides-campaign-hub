time: [23:00] [04-12-26] UTC
agent: [claude-sonnet-4-6 (claude/issue-341-slack-signature-verification)]
worktree: [claude/issue-341-slack-signature-verification]
issue: [341]
type: [security] [backend] [test]
area: [slack_events]

Adds v0 HMAC-SHA256 signature verification to `POST /api/webhooks/slack/events` before any body
parsing, challenge echo, or Bolt dispatch.

`_verify_slack_signature()` reads `SLACK_SIGNING_SECRET` from `current_app.config` with an
`os.environ` fallback. Missing or empty secret → 503. `X-Slack-Request-Timestamp` must match
`[0-9]{1,12}` and be within 300 s of `time.time()`. `X-Slack-Signature` must match
`v0=[0-9a-f]{64}`. The HMAC is computed as `v0=HMAC-SHA256(secret, b"v0:{ts}:{raw_body}")` using
`request.get_data(cache=True)` and compared with `hmac.compare_digest`. Any header format, staleness,
or mismatch check → 401. The secret and body are never logged.

`SLACK_SIGNING_SECRET` is documented in AGENTS.md Local Contracts.

Verification: `python -m pytest -q tests/backend/test_security_fix_1112_slack_signature.py tests/backend/test_smoke.py` (17 passed); `python -m pytest -q tests/backend` (1360 passed, 6 skipped — same skips as before, no regressions).

Limits: not deployed. Railway must have `SLACK_SIGNING_SECRET` set before Slack events will be
accepted (without it the endpoint returns 503).
