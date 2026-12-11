time: [12:00] [11-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/475-tracker-link-email-name-a-contac-6fba12]
issue: [475]
type: [feature]
area: [campaign-hub-backend]

Outcome: the client tracker-link email can now name a contact for questions. `load_config()` in `campaign_manager/services/tracker_client_email.py` reads optional `TRACKER_EMAIL_CONTACT_EMAIL` (ignored with one warning if it fails `_EMAIL_RE`) and `TRACKER_EMAIL_CONTACT_NAME` onto `EmailConfig`. When a contact email is set, `build_message()` replaces the "Just reply to this email" footer line with "This inbox isn't monitored. Questions? Email [Name at ]<address>" (mailto link in HTML, plain sentence as the last text line); name and address are HTML-escaped. With no contact email, output is unchanged. `reply_to` handling, recipient, subject, timing and once-only logic are unchanged.

Verification: `python -m pytest -q tests/backend/test_tracker_client_email.py` (36 passed; 7 new tests cover name+email, email only, unchanged output with neither setting, escaping, config parsing, invalid address warning, and sending with an invalid address).

Limits: nothing deployed; production Railway variables were not touched or verified.
