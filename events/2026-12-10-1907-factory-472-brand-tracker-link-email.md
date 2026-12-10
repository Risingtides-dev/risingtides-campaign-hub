time: [19:07] [10-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/472-brand-the-client-tracker-link-em-9d8a2f]
issue: [472]
type: [feature]
area: [campaign-hub-backend]

Outcome: the client tracker-link email (`build_message` in `campaign_manager/services/tracker_client_email.py`) now sends a branded Rising Tides HTML body: a table-based template with inline styles only, brand colours, bgcolor fallbacks and one gradient "Open your tracker" button. The plain-text part uses the same wording. The template is the module constant `TRACKER_EMAIL_HTML_TEMPLATE`, filled in one regex pass, so escaped campaign text containing braces or `{{...}}` is never substituted again. The label, URL (`quote=True`) and sender name are HTML-escaped as before. The "Questions? Just reply to this email." line appears in both parts only when `TRACKER_EMAIL_REPLY_TO` is set. Recipient, sender, subject, reply_to, timing and once-only logic are unchanged.

Verification: `python -m pytest -q tests/backend/test_tracker_client_email.py` (25 passed; 4 new tests cover the envelope, button href and fallback link, the reply line with and without reply-to, and braces or special characters in the title or URL).

Limits: the HTML was rendered to a sample file but not reviewed in real mail clients. Nothing deployed.
