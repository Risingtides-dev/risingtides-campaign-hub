time: [01:00] [06-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/379-e2cf3e]
issue: [376]
type: [fix] [merge-resolution]
area: [campaign-hub-backend]

Outcome: resolved PR #379 conflicts with main. Main's stricter outreach send route (#404) and claim/finish helpers are kept as-is; the duplicate PR helpers in `db.py` were dropped. The PR's send tests moved to `tests/backend/test_outreach_send_truth.py` beside main's quote-validation tests in `test_outreach_truth.py`; the sub-cent rate-format case was removed because main rejects sub-cent rates.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_send_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py` (183 passed).

Limits: no live ManyChat call was made.
