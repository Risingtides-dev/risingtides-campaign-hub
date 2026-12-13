time: [13:36] [13-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [279-91ff86]
issue: [279]
type: [fix]
area: [notion-intake]

Outcome: addressed Codex review of repeat-booking intake. A reused sound is exempt from the duplicate guard only when both rounds have valid `YYYY-MM-DD` start dates and the same usable sound ID, so the round-window boundary applies and one post cannot count in both rounds. Intake stores the same trimmed CRM page id it looks up, and page-id lookups (including the locked `linked` check) compare trimmed stored values so older padded ids still match. A `linked` save result rechecks the page owner and answers `existing` when it is this title's round.

Verification: `python -m pytest -q tests/backend/test_repeat_booking_intake.py tests/backend/test_blueprints_webhooks.py tests/backend/test_blueprints_campaigns.py tests/backend/test_db.py` — 195 passed.
