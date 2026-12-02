# Staff login rollout (2026-12-02)

Until this rollout the staff Hub answered every route with no credentials: `GET /api/campaigns` returned every campaign's budget, and `GET /api/campaign/<slug>` returned client emails, creator rates, payment status and PayPal emails, on `campaignhub.risingtidesviral.com` and the direct Railway hostname.

People now sign in at `/login` with an `@risingtidesent.com` email and the team password (see `docs/staff-access.md`). Integrations never sent credentials, so the operations they use stay open through `HUB_STAFF_OPEN_OPERATIONS` until each one is given a key. Open operations never return client emails, creator rates, payment status, payment dates or PayPal emails (`REDACTED_FIELDS` in `campaign_manager/utils/staff_access.py`). Campaign budgets still go out on the open reads: the posting control plane (`campaignHubLifecycle.js`) ranks campaigns by `budget.total`, ShipStream's worker and `sync_campaign_queue.py` weight sounds by it, and none of them sends a key yet. Budgets close when those three have grants.

## Callers at rollout

From Railway HTTP logs (reads for the two hours before rollout, writes for the seven days before) and a read-only audit of the code on the Mac mini.

| Caller | How it runs | Operations | Reads money fields? |
| --- | --- | --- | --- |
| Control plane Worker `rt-content-bucket-control-plane` (no User-Agent) | crons every minute and every 15 minutes | `GET campaigns.list_campaigns`, `GET campaigns.list_campaign_captions`; its Sounds page also does `PUT campaigns.set_campaign_sound_link` | `budget.total` ranks campaigns for posting (`campaignHubLifecycle.js:685`, `campaignRanking.js:163`) |
| Worker `rotational-posting-webhook` (`ShipStreamBoard/1.0`, none on results) | weekday crons and every board `/api/pace` | `GET internal.group_stats`, `GET internal.scrape_results`, `POST internal.trigger_scrape` (10:15 UTC Monday to Friday) | no |
| Worker `shipstream` (`shipstream-worker/1.0`, none on stats/results) | hourly sync and weekday crons | `GET campaigns.list_campaigns`, `GET internal.group_stats`, `GET internal.scrape_results`, `POST internal.trigger_scrape` | `budget.total` sets each page's quota weight |
| `ShipStreamSync/1.0` | about every 30 minutes from the office IP; code not found on the Mac mini | `GET campaigns.campaign_detail` for each campaign, `GET campaigns.list_campaigns` | unknown |
| Campaign intake job (`Python-urllib/3.14`, then `python-requests/2.33.1`) | about :01 and :31 from three home and office IPs; code not found on the Mac mini, likely the MacBook Pro | `POST campaigns.create_campaign`, `POST campaigns.create_tracker`, `PUT campaigns.set_cobrand_links`, `PATCH trackers.update_tracker` | unknown |
| Content Lab on Railway (httpx) | every 15 minutes and on sound sync | `GET campaigns.list_campaigns`, `GET campaigns.campaign_detail` | no |
| Mac mini LaunchAgent `com.risingtides.pi-scrape-hourly` (`Python-urllib/3.14`) | 09:00, 15:00, 21:00 local | `GET scrape_tasks.queue` (a failed export ends the run with exit 77) | no |
| control-plane-pad `com.risingtides.cp.new-campaign` (curl, Eric's machine) | every 5 minutes | `GET campaigns.list_campaigns` | no |
| Gutenberg rail `rail tick` / `rail sync-demand` | once per UTC day | `GET campaigns.list_campaigns` | no |
| Slingshot TOS skill (manual) | manual | `GET campaigns.list_campaigns`, `GET campaigns.campaign_detail` | no |

## Open operations at rollout

```json
[
  "GET campaigns.list_campaigns",
  "GET campaigns.list_campaign_captions",
  "GET campaigns.campaign_detail",
  "GET internal.group_stats",
  "GET internal.scrape_results",
  "POST internal.trigger_scrape",
  "POST campaigns.create_campaign",
  "POST campaigns.create_tracker",
  "PUT campaigns.set_cobrand_links",
  "PATCH trackers.update_tracker",
  "PUT campaigns.set_campaign_sound_link",
  "GET scrape_tasks.queue"
]
```

The last two were added about 15 minutes after switch-on, once the audit found them. The intake writes and the sound-link write are still open to anyone, as they were before rollout; they are the first to close.

Staff tools that now need a key and are not on the list: the `rising-tuis` dashboard (`tidedash.py`, eight Hub reads including `/api/creators` and `/api/trackers`), Harbor's ops console (`GET outreach.list_network`, which carries creator rates; its columns go null until it has a grant), ShipStream's `tools/backfill_campaign_niches.py` (`POST campaigns.edit_campaign`) and the Hub's `scripts/internal_groups_cli.py` (only group stats are open).

## Closing the list

For each caller: create a grant in `HUB_STAFF_SERVICE_GRANTS` with only its operations, send it as `Authorization: Bearer <key>` from the caller, check Railway's deploy logs until `hub open operation used without credentials` stops showing its User-Agent, then remove its operations from `HUB_STAFF_OPEN_OPERATIONS`. The posting workers (`rotational-posting-agent`) ship by patching the served bundle, not from main; follow that repo's release notes for them.
