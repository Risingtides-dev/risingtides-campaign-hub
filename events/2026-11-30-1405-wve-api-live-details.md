time: [14:05] [30-11-26] EST
agent: [claude] [fable 5.2]
worktree: [cc/wve-api-live-details]
type: [release]
area: [infra] [docs]

Took the WVE partner API live. Merged PR #319, created the Railway service campaign-hub-client-api from main with the client API entry point, read-only mode and its own key, attached api.risingtidesviral.com (DNS-only CNAME and Railway verification TXT in Cloudflare), and set CLIENT_CAMPAIGN_AUTOLINK on the Hub service. The first deployment of the new service failed because the start command's port placeholder was not expanded; wrapping gunicorn in a shell fixed it.

Verified against the live service: health 200; no key and a wrong key 401; submission 403; unknown ID and Hub routes 404. The scheduler registered client_campaign_autolink and its first run linked the four WVE campaigns. Each campaign's post count and total views equal its Hub report (550 posts in total), and the packaged shell, Python and Node examples ran against it. Updated the partner package with the live base URL and the real refresh interval (the production tracker cache is 45 minutes, not five).

Nothing has been sent to WVE. The staff Hub on the same parent domain still answers reads without credentials; that work is owned separately. Ingesting WVE's posts into our tracker is not built.
