time: [04:05] [03-12-26] EST
agent: [ocean-claude] [claude-sonnet-5-5]
worktree: [factory/334-decommission-manychat-outreach-s-1d9fd2]
type: [refactor]
area: [backend, frontend]

Outreach DMs are now sent outside the Hub (browser automation), so the ManyChat send path, webhook and config were removed. `campaign_manager/blueprints/outreach.py`: deleted `POST /api/campaign/<slug>/outreach/send` (the `api.manychat.com` call), deleted `POST /api/manychat/webhook`, and dropped the `requests` import. Added `POST /api/campaign/<slug>/outreach/mark-sent` taking `usernames` and `message_template`; it moves those drafts to `sent`, stores the personalized message and `sent_at`, rejects non-drafts and unknown users per username, and makes no outbound request of any kind. Draft generation and personalization are unchanged. Removed `MANYCHAT_API_KEY` from `campaign_manager/config.py` (no `.env.example`, docs or deploy config referenced it) and the unused writers `log_manychat_message` and `set_message_intent` from `campaign_manager/db.py`. Frontend: the outreach page's Send flow is now "Mark as sent" with a per-draft "Copy message" action, the ManyChat column and wording are gone, and the network creator form and table no longer show the ManyChat subscriber ID.

No data was dropped: the `manychat_messages` table, the `ManyChatMessage` model, `network_creators.manychat_subscriber_id` and `outreach_messages.manychat_message_id` remain, as do the read-only inbox queries over old history. Existing deployments can unset `MANYCHAT_API_KEY` and remove the ManyChat webhook in ManyChat; supersedes #308 and PR #322.

Verification: `python -m pytest -q tests/backend/test_outreach_send.py tests/backend/test_models.py` (25 passed); `cd frontend && npm run build` succeeded. Not merged or deployed.
