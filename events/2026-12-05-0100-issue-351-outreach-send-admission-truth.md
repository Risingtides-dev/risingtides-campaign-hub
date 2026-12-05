time: [01:00] [05-12-26] EST
agent: [claude-sonnet-4-6]
worktree: [issue-377-outreach-admission-tests]
type: [feature + tests]
area: [outreach]

Added outreach send delivery contract (Parts 1–3 of issue #351):

- `POST /api/campaign/<slug>/outreach/send`: atomic claim/finish semantics via
  `claim_outreach_delivery` (draft→sending, commits before HTTP) and
  `finish_outreach_delivery` (sending→sent or sending→unknown). Key guard: 503
  when `MANYCHAT_API_KEY` is absent, blank, or non-string. Only HTTP 200 with
  `{"status":"success"}` body is confirmed success; all other outcomes become
  `unknown`. `sending` and `unknown` rows are never auto-retried or returned to
  draft.
- `tests/backend/test_outreach_admission.py`: claim-before-HTTP timing, replay
  prevention, four unknown-outcome modes (timeout/connection-error/non-200/
  non-success-body), worker-loss non-retryability.
- `tests/backend/test_outreach_truth.py`: key guard parametrized (None/""/spaces/
  integer), 200-success marks sent, six non-success bodies go to unknown, rate
  formatting (cents preserved).
- `AGENTS.md` Local Contracts: outreach/send contract bullet + verification line.
- `OutreachMessage.status` comment and TS union updated with `sending|unknown`.

Release note: production must already have the PR #314 `outreach_messages.platform`
migration (scripts/migrations/add_outreach_platform.sql); this work adds no schema
changes of its own. `sending` rows left in DB (worker loss) require manual
reconciliation via ManyChat dashboard before moving to `sent` or returning to `draft`.

Verification: `python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_admission.py`
