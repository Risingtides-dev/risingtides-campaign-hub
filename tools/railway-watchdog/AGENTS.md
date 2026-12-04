# railway-watchdog — agent notes

## Ownership

Eric (ecfromthedc) owns deployment and enablement decisions for the watchdog.
Any source merge and resulting Campaign Hub redeployment requires Eric's explicit approval.

## Rollout holds

The watchdog is currently **off** (not deployed, not enabled). Three separate authorizations
are required before it can go live, each in order:

1. **Token provisioning** — a workspace or account Railway token must be created and stored as
   the `RAILWAY_TOKEN` Worker secret.
2. **Deployment** — `wrangler deploy` from `tools/railway-watchdog/` must be run by a human
   with the account credentials. Agents must not run this command.
3. **Enablement** — `WATCH` and `WORKSPACE_ID` must be configured in `wrangler.toml` or via
   `wrangler secret put` and reviewed before the Worker fires its first tick.

Do not deploy, configure secrets, or enable the Worker without explicit authorization for each
step. Keep this file updated when the hold on a step is lifted.

## Read-only gate

`.github/workflows/railway-watchdog.yml` is a CI gate that runs `cargo test`, `cargo clippy`,
and `cargo check --target wasm32-unknown-unknown` on every push that touches
`tools/railway-watchdog/`. It is owned by AgentsWorld and must not be modified by other agents.
