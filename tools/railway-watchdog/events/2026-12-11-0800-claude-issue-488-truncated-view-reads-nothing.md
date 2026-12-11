# 2026-12-11 — Prove truncated view reads nothing (issue #488)

**Branch:** `claude/issue-488-truncated-view-reads-nothing`
**Author:** Claude (automated, issue #488)

## What changed

Added four `expect` assertions to the
`== truncated inventory: guard blocks recovery until view is complete`
section of `tests/smoke.sh`, mirroring the existing pattern from
`== advertised continuation fails`:

- **No health/billing/history reads** — proves `core::truncated_tick`
  returns before any per-environment read loop fires.
- **Saved recovery state preserved** — KV snapshot (minus the three
  streak fields) is identical before and after the tick.
- **`incomplete_views` advanced alongside `truncated_streak`** — both
  counters increment together on each truncated tick.
- **`read_fail_streak` unchanged** — only a failed page-continuation
  counts a read failure; a simple inventory truncation does not.

Four setup variables (`before`, `reads`, `iviews`, `fail_streak`) are
captured before the tick and reuse the same helpers (`kv_state`, `L`,
`jq`) already in the file. Net change: +8 lines.

## Validation

Syntax-checked with `bash -n tests/smoke.sh` ✓

Full end-to-end run requires `wrangler`, `node`, `jq` and `worker-build`
with loopback access; run in CI or on the Mac Studio as noted in the
issue. The factory sandbox denies loopback so only the syntax check ran
here.

## Watchdog status

Off (unchanged).
