time: [12:00] [03-12-26] EST
agent: [ocean-claude (claude-sonnet-5-5)]
worktree: [factory/309-network-and-outreach-accept-inva-7b55de]
issue: [309]
type: [fix] [backend] [test]
area: [outreach] [network]

Network roster and outreach draft writes now validate their payloads before any
database write. `db.add_network_creator`, `db.update_network_creator` and
`db.add_outreach_messages` raise `NetworkInputError`, which the routes in
`campaign_manager/blueprints/outreach.py` return as a fixed 400 that never
echoes the rejected value.

Rules: rates are finite numbers of zero or more (booleans, numeric strings,
NaN and infinity rejected; zero is a valid price); post counts are positive
integers (booleans, fractions and strings rejected); handles must be strings
that stay nonempty after trimming and stripping the leading `@`; request bodies
and the outreach `creators` list must have the right shape. An outreach batch
is validated in full before the single commit, so one bad entry stores nothing.
Network updates now apply only the known editable fields, no longer any
attribute of the model.

Verification: `python -m pytest -q tests/backend/test_network_outreach_validation.py tests/backend/test_outreach_send.py` (104 passed); `tests/backend/test_db.py -k Network`.

Limits: not deployed. Existing stored rows with invalid values are not repaired
and `confirm_outreach` does not re-validate them.
