time: [13:40] [13-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [279-91ff86]
issue: [279]
type: [fix]
area: [notion-intake]

Outcome: addressed review findings on repeat-booking intake. Intake no longer calls `save_creators(slug, [])` after creating a campaign, so a roster added after the insert commits is not deleted. A reused sound is exempt from the duplicate guard only when its owner is in the incoming slug's round family (`save_campaign(round_family=...)`, checked under the advisory lock). A competing insert (`exists`) retries page-ownership and slug allocation up to 5 times. Round slugs trim the base to fit the 255-character column (`db.round_slug`), and `db.is_round_of` recognises them by the same rule. An unlinked legacy campaign gets a sibling only for a strictly later round.

Verification: `python -m pytest -q tests/backend/test_repeat_booking_intake.py tests/backend/test_blueprints_webhooks.py tests/backend/test_db.py tests/backend/test_blueprints_campaigns.py tests/backend/test_blueprints_migrate.py tests/backend/test_hub_write_gate.py` passed.
