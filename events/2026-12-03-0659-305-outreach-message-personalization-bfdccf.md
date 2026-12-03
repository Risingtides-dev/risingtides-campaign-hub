Time: 2026-12-03 06:59 EST
Agent: codex
Worktree: 305-bfdccf
Type: Review fix
Area: Outreach

Updated the mark-as-sent regression to expect `$50.00` in the stored message,
matching the two-decimal format for frozen outreach offers.

Direct checks against the formatter passed for `$0.00`, `$50.00`, `$125.00`,
and `$125.75`. `python -m pytest -q tests/backend/test_outreach_send.py`
stopped during fixture import because the available pytest environment lacked
SQLAlchemy. Installing the test dependencies was blocked by PyPI DNS resolution.

Release verification is pending CI. No live messages, payouts, or deployment.
