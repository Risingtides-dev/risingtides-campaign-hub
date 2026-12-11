# Fix stale truncation contract in watchdog AGENTS.md (#487)

- Time: 2026-12-11 08:10 UTC
- Agent: claude-sonnet (session claude/issue-487-fix-watchdog-agents-stale-truncation)
- Worktree: `claude/issue-487-fix-watchdog-agents-stale-truncation`
- Type: documentation fix; area: `tools/railway-watchdog`
- Outcome: Rewrote the fourth Local Contracts bullet in `tools/railway-watchdog/AGENTS.md`.
  The old text described the pre-#482/#483 mechanism: a truncated-only streak keyed on
  `State.truncated_streak` with `decide` resetting it on the first complete view. The
  updated text describes the current code: `State.incomplete_views` (shared by empty,
  missing-environment, and truncated ticks), the once-per-streak flag `State.truncation_noted`,
  the alert queued by `incomplete_tick` with the fixed title 'Railway watchdog: incomplete
  service inventory', and the reset condition (nonempty, nontruncated, no missing environment).
  Added the PR #482 rule: `Pages::add` validates connections with `core::connection_valid`,
  enforces a nonblank unseen JSON-encoded cursor, caps at eight pages of 25, and counts one
  `read_fail_streak` increment for a failed continuation before returning `core::truncated_tick`.
  Added the PR #483 rule: `Inputs.missing_env` blocks closure in `decide` while allowing
  billing-gated database-first recovery in visible environments; `core::paused_tick` closes
  only when every watched environment was found and every watched service is up. No changes
  to `src/` or `tests/`.
- Verification: `git diff --check` passed. Documentation only; no Cargo or CI effect.
- Release limitations: no production credentials, provisioning, deployment, enablement,
  workflow changes or external writes. Watchdog stays off; release approvals remain with Eric.
