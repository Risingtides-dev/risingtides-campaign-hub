# WVE campaign API: go-live notes (internal, do not send)

WVE Media wants to pull results for their Rising Tides campaigns into their own tracker. `client-package/` is what they get. This file is what has to happen on our side before the base URL and key exist.

## Status on 2026-11-30

- Code: branch `cc/campaign-hub-wve-api-82ca4f`. Not merged, not deployed.
- No client API service exists on Railway. The `campaign-hub` project has only the Hub, Postgres and the backup cron.
- No key has been issued and no campaigns are linked.

## What WVE can see

Only campaigns linked to client ID `wve`. Per campaign: title, artist, song, start date, post count, total views, total likes, freshness fields, and each post's public URL, platform, views, likes and upload date. Budgets, rates, creator payouts, creator rosters and other clients' campaigns are not in any response. The service answers 404 on every Hub route. With `CLIENT_CAMPAIGN_READ_ONLY=true` they cannot submit anything.

## Steps

1. Merge the PR. The Hub redeploys and its normal startup creates the `client_campaign_submissions` table. Nothing else in the Hub changes.
2. Create a second Railway service in the `campaign-hub` project from the same repo, with this start command:

   ```sh
   gunicorn --workers 2 --timeout 30 --bind "0.0.0.0:${PORT:-8080}" 'campaign_manager.client_api:create_client_api()'
   ```

   Variables: `DATABASE_URL` (reference the Postgres service), `SECRET_KEY`, `CLIENT_CAMPAIGN_ID=wve`, `CLIENT_CAMPAIGN_READ_ONLY=true`, `CLIENT_CAMPAIGN_API_KEY` (generate with `openssl rand -base64 36`), plus the Hub's `TIDESTRACKER_API_URL`, `TIDESTRACKER_BASE_URL` and `TIDESTRACKER_SERVICE_KEY` so numbers come from the tracker. Leave every other Hub secret off this service.
3. Use the Railway-generated domain for the base URL, not a `risingtidesviral.com` subdomain. The staff Hub at `campaignhub.risingtidesviral.com` still answers campaign, report and inbox reads with no login, so do not hand a partner a hostname that points at it. Open PR #282 covers the Hub's write routes only. Locking down its reads is still to do.
4. Link WVE's campaigns from the Hub environment. Each command prints the campaign ID WVE will see:

   ```sh
   flask --app campaign_manager client-campaigns link turnpike_troubadours_diamonds_gasoline --client wve
   flask --app campaign_manager client-campaigns link max_mcnown_same_same_sun --client wve
   flask --app campaign_manager client-campaigns link max_mcnown_slow_down_slow_down_same_same_sun --client wve
   flask --app campaign_manager client-campaigns link culture_wars_typical_ways_and_in_the_morning --client wve
   ```

   These four are the Hub campaigns whose artist matches a CRM entry billed to WVE Media. Confirm the list with Seeno before linking. The CRM also has two Blakhat entries billed to WVE with no Hub campaign yet. Link every new WVE campaign the same way when it is created.
5. Check it: `/health` returns 200, the list returns the linked campaigns, one campaign's totals match its Hub report, a request with no key returns 401, and `/api/campaigns` on the new origin returns 404.
6. Send WVE the base URL in the channel and the key in a DM.

## Numbers today (Hub report, 2026-11-30)

| Campaign | Posts | Views |
| --- | --- | --- |
| Culture Wars, "Typical Ways" and "In The Morning" | 67 | 2,091,403 |
| Max McNown, Same Same Sun | 52 | 683,308 |
| Max McNown, Slow Down, Slow Down | 340 | 3,099,556 |
| Turnpike Troubadours, Diamonds & Gasoline | 91 | 726,384 |

## Not covered

- The other direction. Joey asked for WVE's posts to land in our tracker too. Nothing on our side ingests from WVE yet. We need their read API docs and a key from Carlson to build it.
- Rate limiting. The app does not limit requests. Add a limit at the edge if traffic warrants it.
- Comments and shares per post are not in the response.

## Rotating or revoking

Replace `CLIENT_CAMPAIGN_API_KEY` on the client service and restart it. Campaign IDs do not change. Removing the key turns the API off.
