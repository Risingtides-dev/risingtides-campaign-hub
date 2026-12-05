# Issue #383 — Watchdog inventory read failures

- Time 2026-12-04 21:51 EST
- Agent codex
- Worktree `383-16166d` on `factory/383-alert-on-five-consecutive-watchd-16166d`
- Type implementation
- Area `tools/railway-watchdog`

Main already queued an outbox alert at five failed reads. The state now writes
`read_fail_streak` and accepts the previous field name. Unit tests cover the
round-trip, incident reuse and preservation of saved recovery state. The local
smoke scenario starts healthy and checks alert counts, reset and unarmed ticks
using mock inventory HTTP 503s.

Formatting, JavaScript and Bash syntax, and the in-process mock test passed.
The repository's locked test, Clippy and WASM commands were blocked by unavailable
crate downloads. With temporary offline manifests, 32 host tests and host Clippy
passed, and WASM check and Clippy passed against cached Worker 0.8.5. Wrangler
smoke stopped at the missing `worker-build` command and loopback binding was denied.

Source only. Eric's merge and rollout holds apply.
