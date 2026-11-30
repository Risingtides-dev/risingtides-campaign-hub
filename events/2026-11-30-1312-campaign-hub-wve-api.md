time: [13:12] [30-11-26] EST
agent: [claude] [fable 5.2]
worktree: [cc/campaign-hub-wve-api-82ca4f]
type: [feature-request] [handoff]
area: [backend] [testing] [docs]

Carried the local-only client campaign API pilot (codex/campaign-client-pilot, d2b4307) onto current main and extended it for WVE Media, who want to pull results for their campaigns into their own tracker. Added a list route for every campaign linked to the client, the full post list on the single-campaign route (the pilot returned ten), a staff `client-campaigns link` command so existing Hub campaigns can be shared without a client submission, and a read-only mode that turns submission off. Wrote the partner handoff package under docs/handoff/wve: API guide, OpenAPI spec, Postman collection and shell, Python and Node examples, plus internal go-live notes and a Slack draft.

Verified the client API and round-report tests (25 passed with the PostgreSQL replay case on a disposable local database) and the full backend suite before the read-only change. Ran the Hub CLI and the client service against a disposable local PostgreSQL database and ran all three packaged examples against it; a second client's campaign and the budget field did not appear in any response.

Not merged, not deployed. No client service, key or linked campaign exists in production. The staff Hub still answers reads without credentials, so the go-live notes call for the Railway-generated domain. Ingesting WVE's posts into our tracker is not built.
