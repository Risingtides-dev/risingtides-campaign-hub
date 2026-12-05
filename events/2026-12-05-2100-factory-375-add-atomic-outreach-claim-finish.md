# 2026-12-05 21:00 — factory/375-add-atomic-outreach-claim-finish (attempt 1)

Agent: ocean-claude

- Added `claim_outreach_delivery` and `finish_outreach_delivery` to `campaign_manager/db.py`: single conditional UPDATEs (draft -> sending, sending -> sent/unknown); neither returns a row to draft. No route changes.
- Extended the `OutreachMessage.status` comment and the frontend `OutreachMessage` status union with `sending` and `unknown`.
- Added `tests/backend/test_outreach_claim_finish.py`.
- Verified: pytest on test_outreach_send, test_db and the new file; `npx tsc --noEmit`.
