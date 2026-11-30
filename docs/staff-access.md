# Campaign Hub staff access

The staff Hub enforces access at the Flask app on every hostname once `HUB_STAFF_AUTH_ENABLED=true` is set. Railway's `/health` stays available. Creator links, payout administration and the Slack event receiver keep their separate credentials. The partner service keeps its own app and bearer key.

Set `HUB_STAFF_USERNAME` and a strong `HUB_STAFF_PASSWORD` in Railway, and provide them to staff through the team's secret-sharing channel. Visit the Hub root over HTTPS to sign in. Browser mutations require a same-origin HTTPS request.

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

Before enabling enforcement in production, confirm authenticated requests from each deployed reader, webhook and operator tool against the target service. Include ShipStream's campaign lifecycle and captions, the posting board's internal scrape operations, local scraper export and callback paths, CRM webhook senders, and any staff reports shared through older unsigned links. Confirm the staff homepage and authenticated API on the canonical host, then check anonymous denials on the canonical and direct Railway hostnames. Confirm health, creator links and the isolated partner service independently.
