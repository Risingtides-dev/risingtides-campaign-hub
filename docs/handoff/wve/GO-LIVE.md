# WVE campaign API: go-live notes (internal, do not send)

WVE Media wants to pull results for their Rising Tides campaigns into their own tracker. `client-package/` is what they get. This file is what has to happen on our side before the base URL and key exist.

## Status on 2026-11-30: live

- Base URL: `https://api.risingtidesviral.com` (custom domain on the Railway service `campaign-hub-client-api`; `campaign-hub-client-api-production.up.railway.app` also answers).
- Key: the `CLIENT_CAMPAIGN_API_KEY` variable on that service. Copy it from Railway and DM it. It is not written anywhere else.
- Auto-link is on (`CLIENT_CAMPAIGN_AUTOLINK` on the Hub service, scheduler job `client_campaign_autolink`, every 30 minutes). Its first run linked the four campaigns in the table below.
- Checked against the live service: no key or a wrong key returns 401, submission returns 403, an unknown ID and every Hub route return 404, and each campaign's post count and total views equal its Hub report.
- Not sent to WVE yet.

The steps below are what was done, kept for the next partner.

## What WVE can see

Only campaigns linked to client ID `wve`. Per campaign: title, artist, song, start date, post count, total views, total likes, freshness fields, and each post's public URL, platform, views, likes and upload date. Budgets, rates, creator payouts, creator rosters and other clients' campaigns are not in any response. The service answers 404 on every Hub route. With `CLIENT_CAMPAIGN_READ_ONLY=true` they cannot submit anything.

## Steps

1. Merge the PR. The Hub redeploys and its normal startup creates the `client_campaign_submissions` table. Nothing else in the Hub changes.
2. Create a second Railway service in the `campaign-hub` project from the same repo, with this start command:

   ```sh
   gunicorn --workers 2 --timeout 30 --bind "0.0.0.0:${PORT:-8080}" 'campaign_manager.client_api:create_client_api()'
   ```

   Variables: `DATABASE_URL` (reference the Postgres service), `SECRET_KEY`, `CLIENT_CAMPAIGN_ID=wve`, `CLIENT_CAMPAIGN_READ_ONLY=true`, `CLIENT_CAMPAIGN_API_KEY` (generate with `openssl rand -base64 36`), plus the Hub's `TIDESTRACKER_API_URL`, `TIDESTRACKER_BASE_URL` and `TIDESTRACKER_SERVICE_KEY` so numbers come from the tracker. Leave every other Hub secret off this service.
3. Attach a custom domain (WVE uses `api.risingtidesviral.com`: a DNS-only CNAME plus Railway's `_railway-verify` TXT record in Cloudflare). The staff Hub at `campaignhub.risingtidesviral.com` sits on the same parent domain and still answers campaign, report and inbox reads with no login; that access work is tracked separately and should land before or soon after a partner gets the address. In the start command, wrap gunicorn in `sh -c '...'` as shown in the service settings, because Railway does not expand `${PORT}` otherwise.
4. Turn on automatic linking on the **Hub** service (not the client service) by setting:

   ```
   CLIENT_CAMPAIGN_AUTOLINK={"wve":{"email_domains":["wve.la","wvemedia.com"],"partner_contains":["wve media"],"notes_contains":["bill to: wve media"]}}
   ```

   Every 30 minutes the Hub reads CRM entries from the last 120 days, keeps the ones whose contact email domain, Label/Distro Partner or notes match the rule, and links any Hub campaign with the same artist, a matching song, and a start date within 14 days before to 45 days after the CRM entry. It only adds links and never removes one. Preview it any time with `flask --app campaign_manager client-campaigns autolink --dry-run`. A dry run of the matching against the live CRM and the live campaign list on 2026-11-30 picked exactly the four campaigns below out of 551 and nothing else.

   The two Blakhat CRM entries have no Hub campaign yet. They link on their own once the campaign is created, as long as it starts within 45 days of the CRM entry (or its Desired Start Date once that is filled in).

   A campaign that falls outside those rules can still be linked by hand. Each command prints the campaign ID WVE will see:

   ```sh
   flask --app campaign_manager client-campaigns link turnpike_troubadours_diamonds_gasoline --client wve
   flask --app campaign_manager client-campaigns link max_mcnown_same_same_sun --client wve
   flask --app campaign_manager client-campaigns link max_mcnown_slow_down_slow_down_same_same_sun --client wve
   flask --app campaign_manager client-campaigns link culture_wars_typical_ways_and_in_the_morning --client wve
   ```

   These are the four the automatic job finds today, so with the setting above you do not need to run them.
5. Check it: `/health` returns 200, the list returns the linked campaigns, one campaign's post count and views match its tracker page (`risingtides-tracker.com/<tracker id>`), not just its Hub report, a request with no key returns 401, and `/api/campaigns` on the new origin returns 404.
6. Send WVE the base URL in the channel and the key in a DM.

## 2026-12-02: tracker parity fix

WVE reported the API listing 91 of the Turnpike tracker's 186 posts with stale views. The report built its post list from the scraper's matches, and the tracker overlay never matched because the tracker drops `www.` from URLs. #323 and #324 make the tracker's posts the post list. Live after deploy, all four campaigns equal their trackers: Turnpike 186 posts / 2,593,613 views, Slow Down 313 / 5,878,737, Same Same Sun 51 / 4,767,825, Culture Wars 56 / 6,368,882, every post dated. The table below is the pre-fix Hub report and was wrong.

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
