time: [13:45] [30-11-26] EST
agent: [claude] [fable 5.2]
worktree: [cc/campaign-hub-wve-api-82ca4f]
type: [feature-request]
area: [backend] [testing] [docs]

Added automatic linking so a partner's future campaigns reach the client API without a staff step. Hub campaigns carry no client, so the job reads recent Notion CRM entries, attributes them to a client by a configured rule (contact email domain, Label/Distro Partner, or billing note), and links unlinked Hub campaigns with the same artist, a matching song and a nearby start. It runs on the Hub scheduler every 30 minutes when CLIENT_CAMPAIGN_AUTOLINK is set, only adds links, and has a dry-run CLI.

Verified with new unit tests and the full backend suite. Read the live CRM through the new code path with a read-only query: 256 recent entries, five attributed to WVE. Ran the matching over those entries and the live list of 551 Hub campaigns without writing anything: it selected the four WVE campaigns and no others.

Not merged, not deployed, and the rule is not set in production. The two Blakhat CRM entries have no Hub campaign to link yet.
