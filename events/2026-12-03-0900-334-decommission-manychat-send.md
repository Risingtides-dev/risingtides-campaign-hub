time: [09:00] [03-12-26] EST
agent: [claude-sonnet-4-6]
issue: [334]
type: [decommission] [backend] [frontend]
area: [outreach] [config]

ManyChat outreach sending decommissioned. Rising Tides no longer sends creator
DMs through ManyChat — Jake sends outreach via browser automation outside the
Hub. The Hub was the only risk here: the old `send_outreach` path could fire
real DMs by calling `https://api.manychat.com/fb/sending/sendContent`, and the
`/api/manychat/webhook` route could receive and process inbound ManyChat events.
Both are gone.

Changes:
- `campaign_manager/blueprints/outreach.py`: `send_outreach` rewritten as
  "mark as sent" — personalizes and records the message, transitions draft
  status to sent, makes no outbound HTTP call. The `/api/manychat/webhook`
  route is removed entirely.
- `campaign_manager/config.py`: `MANYCHAT_API_KEY` removed.
- `frontend/src/pages/CampaignOutreach.tsx`: "Send Offers" → "Mark as Sent";
  ManyChat column removed from creator table; confirmation dialog updated;
  per-draft "Copy message" clipboard button added so the operator can copy
  the personalized text before marking.
- `frontend/src/pages/NetworkCreators.tsx`: ManyChat subscriber ID column
  removed from table; subscriber ID field removed from add/edit form.

Not touched: `manychat_messages` table, `ManyChatMessage` model,
`manychat_subscriber_id` column on `network_creators`, `manychat_message_id`
on `outreach_messages`. Historical data and the column remain; no schema
migration required.

Supersedes #308 and PR #322.
