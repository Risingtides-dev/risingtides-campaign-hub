time: [14:30] [02-12-26] EST
agent: [claude] [opus 5.5]
worktree: [cc/wve-api-docs]
type: [release]
area: [backend] [docs]

#323 deployed to both Railway services and the live WVE API matched the tracker on posts and views for all four campaigns, but 95 Turnpike posts had empty upload dates: tracker rows cached before the published_at parse carried an empty posted_at. #324 falls back to the raw tracker row's published_at. After its deploy every post on all four campaigns is dated and every count and view total equals the tracker. Carlson was told it is live. AGENTS.md and the WVE go-live record now say the client API reports tracker posts and that the release check compares against the tracker page, not the Hub report.
