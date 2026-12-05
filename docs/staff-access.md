# Campaign Hub staff access

The staff Hub enforces access at the Flask app on every hostname once `HUB_STAFF_AUTH_ENABLED=true` is set. Railway's `/health` stays available. Creator links (`/creator`, `/payout` and their API), payout administration and the Slack event receiver keep their separate credentials. The partner service keeps its own app and bearer key.

## People

Staff sign in at `/login` with a company email address and the team password, the same model as the finance dashboard. Set:

- `HUB_STAFF_PASSWORD`: the team password (at least 8 characters). Share it through the team's secret-sharing channel. Changing it signs everyone out.
- `HUB_STAFF_EMAIL_DOMAINS`: comma-separated domains allowed to sign in. Default `risingtidesent.com`.
- `HUB_STAFF_SESSION_DAYS`: how long a sign-in lasts. Default 7.

A sign-in sets the `rt_hub_session` cookie (signed with `SECRET_KEY`, HttpOnly, Secure, SameSite=Lax). Signed-out page loads redirect to `/login?next=<page>`; signed-out API calls answer 401 with `X-Hub-Auth: sign-in`, which the staff app turns into the same redirect. Sign-in attempts are limited to 10 per address per 15 minutes per worker. On Railway the address the app sees is Railway's edge, not the person, so the limit is shared per edge: sustained guessing can delay a real sign-in by up to 15 minutes, and a spoofed header cannot bypass it. The email is not verified: anyone with the team password can sign in under any address on an allowed domain, so the email identifies, it does not authenticate. Browser writes require a same-origin HTTPS request.

## Integrations

For the existing staff SPA, the server supplies `HUB_WRITE_KEY` to the current request only after signed-session and same-origin checks, for the explicit endpoint/method allowlist in `hub_auth.STAFF_WRITE_OPERATIONS`. It requires a configured 32+ character key and preserves explicit caller headers and route guards. Tracker group/link updates qualify; upstream renames, manual cron, migrations and internal captions require an explicit key. The key never goes to the browser. Services and open operations must supply their own write header.

Set `HUB_STAFF_SERVICE_GRANTS` to issue separate bearer credentials to integrations. Each grant contains one key and the Flask endpoint and HTTP method pairs that it can call. A GET grant also allows HEAD. Example configuration with a placeholder:

```json
{
  "posting-control-plane": {
    "key": "replace-with-a-unique-high-entropy-key",
    "operations": [
      "GET campaigns.list_campaigns",
      "GET campaigns.list_campaign_captions"
    ]
  }
}
```

`HUB_STAFF_OPEN_OPERATIONS` is a JSON list of `"METHOD endpoint"` operations that stay reachable with no credentials, for integrations that do not send a key yet. Each use is logged at most every ten minutes per caller as `hub open operation used without credentials`, with the caller's User-Agent and address. Give each caller a grant, watch the log until its operations stop appearing, then remove them from the list. An unknown endpoint in either setting stops the app from starting.

Before enabling enforcement in production, list every unattended caller from Railway's HTTP logs (method, path, User-Agent) and either grant it a key or put its operations on the open list. Callers seen on 2026-12-02 and what they call are recorded in `docs/handoff/staff-login-rollout.md`.

## Hub-key read policy

`hub_auth.install_read_gate` runs after staff access, so sign-in, scoped grants and redaction answer first; a staff session never substitutes for the Hub key. GET/HEAD `/api/paypal/<username>`, `/api/campaign/<slug>/cobrand/raw` and `/api/webhooks/slack/debug` always require `X-Hub-Write-Key` (503 unset or short, 401 missing or wrong, 429 after repeated failures). When `HUB_READ_KEY_REQUIRED` is `1`, `true` or `yes`, other `/api/*` reads need the same key, except the exact paths `/api/campaigns` and `/api/campaigns/captions` (any query string; trailing slashes stripped) and endpoints with their own authentication (creator payout links, payout admin and batches, Slack events, Notion webhook, Notion sync, staff auth). Health, OPTIONS and non-read methods are outside the gate. The flag is off by default.

Release condition: set a strong `HUB_WRITE_KEY` and deliver it securely to every caller of the three always-keyed reads before merging; the SPA's payout-email lookup (`/api/paypal/<username>`) needs a server-side caller or delegation before it works for browsers. Leave `HUB_READ_KEY_REQUIRED` unset until every affected caller sends the key. Never put the key in frontend source, Vite build variables or a public bundle.
