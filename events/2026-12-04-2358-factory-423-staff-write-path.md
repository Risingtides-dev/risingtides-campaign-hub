time: [23:58] [04-12-26]
agent: [codex (local factory run)] [codex]
worktree: [factory/423-enforce-the-hub-write-key-across-23eb33]
type: [bug report]: PR #426 review, issue #423, attempt 2
area: [backend]: Staff browser mutation authorization

The finding was correct: the new global write gate rejected the existing signed-in SPA. After staff session and same-origin validation, the server now supplies its strong configured write key only for the audited frontend endpoint/method allowlist and only when the caller supplied no header. Existing guards still run. Tracker delegation accepts only group/link fields; renames, cron, migrations and captions stay key-only. No frontend changes or secret exposure.

Verification command: `TMPDIR="$PWD/.factory-scratch/tmp" CARGO_HOME="$PWD/.factory-scratch/cargo-home" CARGO_TARGET_DIR="$PWD/.factory-scratch/target" PYTHONDONTWRITEBYTECODE=1 /private/tmp/ch307-venv/bin/python -m pytest -q tests/backend/test_hub_write_gate.py tests/backend/test_staff_access.py tests/backend/test_security_fix_1112_payout_routes.py tests/backend/test_security_fix_1112_notion_webhook.py tests/backend/test_security_fix_1112_slack_signature.py tests/backend/test_tracker_rename.py tests/backend/test_sound_assignments_auth.py tests/backend/test_cron_toggle_retired.py tests/backend/test_cron_diag_retired.py tests/test_scheduler_job_lease.py`
Result: 193 passed, 3 disposable-PostgreSQL tests skipped, 2 existing Sound Assignments redirect tests blocked by sandbox `socket.bind` PermissionError. All changed gate regressions passed. The default Python lacked flask_compress; the existing Python 3.11 environment needed no dependency changes. Reviewed-head GitHub backend CI was green. No full suite rerun or CI changes.
Release: local only; no commit, push, PR edit, merge, production-variable changes or deployment. Railway credential configuration and secure caller rollout remain unverified merge prerequisites documented in AGENTS.md. Updated the root mutation contract and staff-access guide; existing child ownership/index contracts are unchanged.
