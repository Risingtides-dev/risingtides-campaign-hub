# Reject blank outreach templates before claiming drafts (#400)

- Time: 2026-12-05 23:00 EST
- Agent: ocean-claude (Ocean claude-code/claude-sonnet-5-5)
- Worktree: factory/400-restore-guarded-manychat-outreac-895ac8
- Type: backend fix and regression test
- Area: outreach delivery

Addressed the Codex review finding on PR #404: `POST /api/campaign/<slug>/outreach/send` with `{}`, malformed JSON, a non-object body, or a blank or non-string `message_template` previously claimed every draft and sent empty text, stranding rejected rows in `unknown`. The route now returns 400 (`message_template is required`) after the provider-key check and before any draft read, claim or provider call.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py` with test-owned SQLite rows and mocked HTTP.
