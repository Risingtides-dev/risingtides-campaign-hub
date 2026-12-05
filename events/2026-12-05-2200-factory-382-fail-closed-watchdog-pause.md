time: [22:00] [05-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/382-fail-closed-when-the-watchdog-ca-164457]
issue: [382]
type: [feature] [watchdog]
area: [railway-watchdog]

Outcome: main already failed closed on a `paused` KV read error or nonblank value (`core::actions_paused`) but skipped Railway entirely, so an open incident could never close during a pause. A paused tick now reads the Railway inventory read-only through `check` and `core::paused_tick` closes an open incident (existing Close message) only when every watched environment was found and every watched service is up. It runs no health checks, billing calls or actions, keeps tries, health counters, restore state and read-failure streak, and a failed read changes nothing. The KV error log line is now fixed text. Alerts still drain. Docs: README pause section, new/updated `tools/railway-watchdog/AGENTS.md` holds (Eric approved the source merge; token, human deployment and enablement stay separate), root AGENTS.md index. Smoke script gains a paused incident-closure case and a jq-1.7-safe parenthesization of an existing expression. The Worker stays off.

Verification: cargo fmt --check, cargo test --locked, cargo clippy --locked --all-targets -- -D warnings, cargo check/clippy --locked --target wasm32-unknown-unknown, bash -n and a full local `bash tests/smoke.sh` (ALL PASS).

Limits: KV read errors are covered by unit tests only; local Wrangler KV cannot inject them. Not merged, deployed or enabled.
