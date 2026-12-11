# App-wide Hub write gate: conflict resolution with main

- Agent: ocean-claude (factory run risingtides-campaign-hub-381-9638f2, attempt 1)
- Branch: factory/342-add-app-wide-hub-write-gate-befo-24c9b1
- Issue: Risingtides-dev/risingtides-campaign-hub#342 (part of #282), PR #381

Main merged its own app-wide write gate (`hub_auth.install_write_gate`, `install_read_gate`, staff-session key delegation, `tests/backend/test_hub_write_gate.py`, `tests/backend/test_hub_read_gate.py`) while this PR was open. It covers the same contract as this PR: key required on every non-exempt POST/PUT/PATCH/DELETE, always-keyed PII/debug reads, `HUB_READ_KEY_REQUIRED`, and `write_internal_captions` through `hub_write_guard()`.

Resolved the conflicts in AGENTS.md, `campaigns.py`, `hub_auth.py` and six test files by keeping main's version. The PR's duplicate gate (registered before staff access, which would have refused every staff-session dashboard write), its staff-credentials shortcut, its parallel test file and the matching test edits were dropped. Nothing else of the PR remains; this entry is the only change.
