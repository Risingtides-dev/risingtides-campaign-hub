# Client campaign API pilot

The pilot accepts briefs for staff review and returns delivery metrics for the Hub campaign that staff links to each approved brief.

## Client requests

Use HTTPS on the dedicated client API origin. Send the assigned key in the `Authorization: Bearer <key>` header. Store the key server-side.

| Request | Result |
| --- | --- |
| `POST /api/v1/campaigns` | Accepts `artist`, `song`, `sound_url` (HTTPS TikTok URL), and `brief` as JSON strings. Requires an `Idempotency-Key` header of 1–128 letters, digits, periods, underscores, colons, or hyphens. |
| `GET /api/v1/campaigns/{id}` | Returns the submission status and, once linked, the campaign's tracking summary. Use the ID or the relative `Location` returned by submission. |
| `GET /api/v1/campaigns` | Lists every campaign the client owns, oldest first, with headline totals and no post lists. |

### Example submission

```json
{
  "artist": "Example Artist",
  "song": "Example Song",
  "sound_url": "https://www.tiktok.com/music/Example-Song-123",
  "brief": "Track creator posts for this release."
}
```

A new submission returns HTTP 201, a campaign request `id`, `status: "pending_review"`, and UTC `submitted_at`. Repeating the same brief with the same idempotency key returns HTTP 200 with the same ID and current status. Reusing that key for a different brief returns HTTP 409. Keep the same idempotency key when retrying a timed-out request.

Tracking responses use `pending_review`, `approved`, or `rejected`. `tracking` is null until an approved submission has a report. When available, it includes campaign title and start date, matched post count, views, likes, and source and freshness fields. The single-campaign response adds `posts`, every qualifying post with its public URL, platform, views, likes and upload date sorted by views, and `top_posts`, the first ten of that list. Responses also carry the `artist` and `song` so the client can match IDs to its own records. `fetched_at` and `stale_since` can be null. Counts follow Hub's round-qualified report. Unknown IDs and IDs owned by another client both return HTTP 404. Requests with invalid credentials return HTTP 401.

## Staff review

Run these commands from the internal Hub environment using its database configuration.

```sh
flask --app campaign_manager client-campaigns pending
flask --app campaign_manager client-campaigns review SUBMISSION_ID --campaign HUB_CAMPAIGN_SLUG
flask --app campaign_manager client-campaigns review SUBMISSION_ID --reject
```

To give a client an existing Hub campaign without a submission, link it directly. The command prints the campaign ID the client will see, and refuses a campaign that is already linked.

```sh
flask --app campaign_manager client-campaigns link HUB_CAMPAIGN_SLUG --client CLIENT_ID
```

To link a partner's new campaigns without any staff step, set `CLIENT_CAMPAIGN_AUTOLINK` on the internal Hub service to a JSON object keyed by client ID:

```json
{"CLIENT_ID": {"email_domains": ["partner.example"], "partner_contains": ["partner media"], "notes_contains": ["bill to: partner media"]}}
```

The Hub scheduler then runs every `CLIENT_CAMPAIGN_AUTOLINK_INTERVAL_MINUTES` (default 30, clamped 5 to 1440). It reads CRM entries created in the last 120 days, attributes an entry to a client when its Key Contact Email domain, Label/Distro Partner or notes match that client's rule, and links each unlinked Hub campaign that is the same release: same artist, a song contained in the other's song text (skipped while the CRM song is a placeholder), and a start within 14 days before to 45 days after the entry. An entry or campaign that matches two clients is skipped. The job only adds links. Run `flask --app campaign_manager client-campaigns autolink --dry-run` to preview. It needs `NOTION_API_KEY` and is omitted when no rule is configured.

Set `CLIENT_CAMPAIGN_READ_ONLY=true` on the client service for a partner that only reads results. Submission then returns HTTP 403 and the two read routes are unchanged.

Review the brief and confirm the Hub campaign belongs to the requesting client. Match the artist, song, sound and round before linking. Create the campaign through the usual Hub/CRM workflow if needed. Approval grants tracking access to the linked campaign. Use the existing Hub workflows for booking, scraping, posting and payouts. A campaign can be linked to one submission. Rejected submissions remain visible to their owner with null tracking.

## Service setup

1. Roll out the internal Hub revision first so its existing database initialization creates `client_campaign_submissions`.
2. Run a separate service from the same revision with the explicit entry point below. Supply `DATABASE_URL` for the shared database, a stable `CLIENT_CAMPAIGN_ID`, a high-entropy `CLIENT_CAMPAIGN_API_KEY`, and Railway's required `SECRET_KEY`. Supply the Hub's TidesTracker settings if needed for provider-backed metrics. Keep staff-only credentials and scheduler configuration out of this service.
3. Route the client origin over TLS, rate-limit it at ingress, and avoid logging authorization headers and request bodies. Confirm `/health` returns 200 and the origin returns 404 for staff and SPA routes, even with the client key. Restrict the existing staff origin and any direct origin to authorized users and separately authenticated service callers before handing out the pilot key.
4. Exercise submission, replay, review, tracking and a foreign-ID denial with designated test data. Give the client the dedicated origin and key through your normal secret-sharing channel.

```sh
gunicorn --workers 2 --timeout 30 --bind "0.0.0.0:${PORT:-8080}" \
  'campaign_manager.client_api:create_client_api()'
```

Rotate the key by replacing the service secret and restarting the client service. Keep the client ID unchanged so prior submissions stay accessible. Removing the key disables access.
