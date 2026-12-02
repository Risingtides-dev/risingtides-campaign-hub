time: [14:15] [02-12-26] EST
agent: [claude] [opus 5.5]
worktree: [cc/hub-staff-login]
type: [feature-request]
area: [backend] [frontend] [infra]

The staff Hub answered every route without credentials (confirmed today: /api/campaigns returned 38 campaigns with budgets, /api/creators the full roster). Replaced the unused HTTP Basic gate with a sign-in like the finance dashboard: an @risingtidesent.com email plus the team password sets a signed HttpOnly cookie for 7 days; signed-out pages redirect to /login and the app redirects on the X-Hub-Auth 401; sidebar sign-out; password rotation signs everyone out; sign-in attempts are rate limited. Railway HTTP logs showed about ten unattended callers (posting control plane and worker, ShipStream sync, board and worker, the campaign intake job, a daily scrape trigger) and none sends credentials, so HUB_STAFF_OPEN_OPERATIONS keeps their operations open and logged, and open operations never return budgets, client emails, creator rates, payment status or PayPal emails. Rollout record and caller table in docs/handoff/staff-login-rollout.md. Backend suite and frontend build, tests and lint pass.
