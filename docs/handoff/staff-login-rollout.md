# Staff login rollout (2026-12-02)

Until this rollout the staff Hub answered every route with no credentials: `GET /api/campaigns` returned every campaign's budget, and `GET /api/campaign/<slug>` returned client emails, creator rates, payment status and PayPal emails, on `campaignhub.risingtidesviral.com` and the direct Railway hostname.

People now sign in at `/login` with an `@risingtidesent.com` email and the team password (see `docs/staff-access.md`). Integrations never sent credentials, so the operations they use stay open through `HUB_STAFF_OPEN_OPERATIONS` until each one is given a key. Open operations never return client emails, creator rates, payment status, payment dates or PayPal emails (`REDACTED_FIELDS` in `campaign_manager/utils/staff_access.py`). Campaign budgets still go out on the open reads: the posting control plane (`campaignHubLifecycle.js`) ranks campaigns by `budget.total`, ShipStream's worker and `sync_campaign_queue.py` weight sounds by it, and none of them sends a key yet. Budgets close when those three have grants.

## Unattended callers seen in Railway HTTP logs

Reads from the two hours before rollout; writes from the seven days before.

| Caller (User-Agent, source) | Operations | Rate |
| --- | --- | --- |
| none, Cloudflare | `GET /api/campaigns` | every minute |
| none, Cloudflare | `GET /api/campaigns/captions` | a few per hour |
| `ShipStreamSync/1.0`, office IP | `GET /api/campaign/<slug>`, `GET /api/campaigns` | about 75 per hour |
| `ShipStreamBoard/1.0` and none, Cloudflare | `GET /api/internal/groups/<id>/stats`, `GET /api/internal/results` | a few per hour |
| `shipstream-worker/1.0`, Cloudflare | `GET /api/campaigns` | a few per hour |
| `Python-urllib/3.14`, office and home IPs | `GET /api/campaigns`, `POST /api/campaign/create` | intake job at about :01 and :31 |
| `python-requests/2.33.1`, same IPs | `POST /api/campaign/<slug>/create-tracker`, `PUT /api/campaign/<slug>/cobrand`, `PATCH /api/trackers/<id>` | right after each create |
| none, Cloudflare | `POST /api/internal/scrape` | daily at 10:15 UTC |

Code that calls the Hub lives in `rotational-posting-agent` (control-plane worker captions and lifecycle, main worker), `shipstream` (worker, `tools/sync_campaign_queue.py`), `content-posting-lab/services/campaign_hub.py`, the Gutenberg rail (`rail/src/sync.rs`), `harbor`, the `rising-tuis` dashboards and the Slingshot captions skill.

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
  "PATCH trackers.update_tracker"
]
```

The four intake writes are still open to anyone, as they were before. They are the first to close: give the intake job a grant, then drop them from the list.

Staff tools that are not on the list and will need a key: the `rising-tuis` dashboard (`tidedash.py` reads `/api/creators`, `/api/internal/creators`, `/api/internal/groups`, `/api/trackers` and more) and Harbor's Campaign Hub client (`/api/creators`, `/api/network`), which is not live yet.

## Closing the list

For each caller: create a grant in `HUB_STAFF_SERVICE_GRANTS` with only its operations, send it as `Authorization: Bearer <key>` from the caller, check Railway's deploy logs until `hub open operation used without credentials` stops showing its User-Agent, then remove its operations from `HUB_STAFF_OPEN_OPERATIONS`. The posting workers (`rotational-posting-agent`) ship by patching the served bundle, not from main; follow that repo's release notes for them.
