time: [06:53] [12-03-26] EST
agent: [codex]
issue: [305]
type: [fix] [backend] [test]
area: [outreach]

Personalized outreach messages now format the frozen offered total with two
decimal places, preserving cents and making whole-dollar values explicit. Added
mocked mark-as-sent route coverage for 125.75 and 125.00; both checks prohibit
outbound HTTP and verify the stored total remains unchanged.

Verification: `python3 -m pytest -q tests/backend/test_outreach_send.py` could
not run because pytest is not installed in the available Python environment
(`No module named pytest`). `python -m pytest ...` was also unavailable because
there is no `python` command. No live messaging, payout or deployment occurred.
