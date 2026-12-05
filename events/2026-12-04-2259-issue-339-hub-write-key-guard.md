# 2026-12-04 — Hub write-key guard on payout and abuse routes (issue #339)

**Agent:** claude-sonnet-4-6 (Claude Code, session https://claude.ai/code/session_01B8ZPPxugJz2CHYH4xRCTmL)
**Branch:** claude/issue-339-hub-write-key-guard
**PR:** opened against main

## What changed

Created `campaign_manager/utils/hub_auth.py` with the Hub write-key guard:
`configured_key()`, `presented_key_valid()`, `hub_write_guard()`,
`guard_mutating_methods()`, `require_hub_write_key` decorator, and a
`SlidingWindowLimiter`-backed per-IP brute-force limiter (10 failures / 600 s).

Applied the guard to:
- **campaigns.py** — `add_creator`, `edit_creator`, `toggle_paid`,
  `remove_creator`, `remove_creator_by_body` (decorator)
- **inbox.py** — `inbox_add`, `inbox_approve`, `inbox_dismiss` (decorator)
- **migrate.py** — `migrate_paypal_bulk`, `migrate_inbox_bulk`,
  `migrate_internal` (decorator; `campaign-full` keeps its inline check)
- **creator_library.py** — `add_creator` (POST), `patch_creator` (PATCH) (decorator)
- **sound_assignments.py** — `before_request(guard_mutating_methods)` on the blueprint
- **outreach.py** — `before_request(guard_mutating_methods)` on the blueprint

Updated `tests/backend/conftest.py`: default `client` fixture sends the test key;
new `anon_client` fixture sends no key.

Added `tests/backend/test_security_fix_1112_payout_routes.py` with 42 tests
covering 503 (unconfigured) and 401 (key missing) for every guarded route family.

Updated `AGENTS.md` Local Contracts with the new guard contract.

## Test result

`python -m pytest -q tests/backend/` — 1387 passed, 6 skipped (pre-existing
Postgres-only skips), 0 failures.
