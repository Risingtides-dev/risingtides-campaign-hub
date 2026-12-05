# Restore guarded ManyChat outreach delivery (#400)

- Time: 2026-12-04 22:12 EST
- Agent: codex (studio)
- Worktree: factory/400-restore-guarded-manychat-outreac-895ac8
- Type: backend change and regression tests
- Area: outreach delivery

Restored sendContent behind the existing staff and Hub write guards. Missing or invalid Flask provider configuration disables delivery before draft access. Claim and commit personalized text before HTTP; only HTTP 200 with JSON object status success confirms sent and stamps sent_at. All other provider outcomes remain unknown, and worker loss leaves sending reserved; reconcile both before retrying. No raw provider diagnostics are exposed. The retired webhook stays retired.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py` — 164 passed using test-owned SQLite rows and mocked HTTP. Full suite deferred to CI per factory instructions.

Release lead: verify production already has the platform column migration `scripts/migrations/add_outreach_platform.sql` (#314) and forward the server-side environment key into Flask config before enabling delivery. Neither production prerequisite nor real provider delivery was verified here.
