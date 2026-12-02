time: [14:30] [02-12-26] EST
agent: [claude] [opus 5.5]
worktree: [cc/hub-login-rollout-notes]
type: [release]
area: [infra] [backend]

Turned on staff sign-in in production at 19:06 UTC: set HUB_STAFF_PASSWORD (the team password john chose), HUB_STAFF_OPEN_OPERATIONS and HUB_STAFF_AUTH_ENABLED=true on risingtides-campaign-hub. Verified live: staff API routes answer 401 on both hostnames, Hub pages redirect to /login, /login, /creator, /payout, /health and assets stay public, wrong domain and wrong password get their errors, and open reads come back without client emails, creator rates, payment status or PayPal emails while budgets stay for the posting rankers. The control plane's every-minute campaign read kept getting 200. A read-only code audit then found two callers missing from the list (control plane sound-link PUT, the Mac mini scrape export's queue read); added both at about 19:20 UTC and confirmed they pass. ShipStreamSync and the campaign intake job have no code on the Mac mini (likely the MacBook Pro). Rollback is HUB_STAFF_AUTH_ENABLED=false. Rollout record updated with the full caller table and the tools that now need keys.
