time: [23:26] [04-12-26] EST
agent: [ocean-claude (claude-sonnet-5-5)]
worktree: [claude/issue-350-outreach-payload-validation]
issue: [350]
type: [fix] [backend] [test]
area: [outreach] [network]

Main already landed the network/outreach validators (`_clean_handle`, `_clean_money`,
`_clean_posts`, `_validate_network_fields`, `NetworkInputError`), so on merge this change
keeps main's `campaign_manager/db.py` as is and drops the duplicate `_outreach_*` /
`_network_data` helpers it had added.

What remains from this change:
- `campaign_manager/blueprints/outreach.py`: network add/edit and outreach add answer 400
  for non-object / non-list bodies and catch `ValueError` (the base of `NetworkInputError`).
- `tests/backend/test_outreach_truth.py`: extra contract tests merged into main's file for
  sub-cent rejection, integral-float post counts, the 255-char handle limit, batch
  atomicity, cent-precise acceptance and literal handle identity.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_network_outreach_validation.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_booking_wizard_quote.py tests/backend/test_db.py::TestNetworkCreators` (216 passed).
