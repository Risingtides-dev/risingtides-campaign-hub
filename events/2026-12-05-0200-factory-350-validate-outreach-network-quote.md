# Event: Network and outreach quotes reject sub-cent rates and accept integral post counts

- **Time** 2026-12-05 02:00 UTC
- **Agent** ocean-claude (claude-sonnet-5-5) on local
- **Worktree** risingtides-campaign-hub-350-f1c684, factory attempt 1
- **Type** Validation
- **Area** Network roster and outreach drafts

Most of the issue (whole-batch validation, 400 mapping, literal `lower(username)` matching) was already on main from #338. This change closes the remaining gaps in `campaign_manager/db.py`: rates with sub-cent digits are rejected rather than rounded (checked through `Decimal`), integral float post counts such as 2.0 are accepted and stored as integers, and handles longer than 255 characters are rejected. Added `tests/backend/test_outreach_truth.py`, updated the shared bad-input lists, and added an AGENTS.md contract and verification line. The send path is untouched.

```sh
python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_network_outreach_validation.py tests/backend/test_booking_wizard_quote.py tests/backend/test_db.py::TestNetworkCreators tests/backend/test_outreach_send.py
```
