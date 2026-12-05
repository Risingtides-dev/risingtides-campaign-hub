# 2026-12-04 20:18 EST — Normalize tracker overlay UUIDs (#347)

Agent `codex` · Worktree `347-69d79f` · Type fix · Area tracker API

Local tracker PATCH validates both overlay fields before writing and uses the canonical UUID for assignment, linking, roster seeding, and the response.
Verification `python -m pytest -q tests/backend/test_tracker_names_population.py` passed all 20 tests on Python 3.13.
Release scope is a branch candidate. Existing case variants are reserved for reviewed reconciliation.
