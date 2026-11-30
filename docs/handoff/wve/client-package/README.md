# Rising Tides Campaign API (v1)

A read-only API for your Rising Tides campaigns: list every campaign we run for you, pull live totals, and pull every creator post with its current views and likes.

Everything here is scoped to your account. Your key can only see your campaigns. New campaigns are added to the list automatically once they are set up on our side, usually within half an hour, so re-read the list on every sync rather than storing it once.

## What you get from us

| Item | How it arrives |
| --- | --- |
| Base URL | Sent with this package |
| API key | Sent privately, never in a channel |
| This guide, `openapi.yaml`, a Postman collection, and runnable examples | This package |

## Quick start

```sh
export RT_BASE_URL="https://<base URL we sent you>"
export RT_API_KEY="<your key>"

# 1. Every campaign you have with us, with headline totals
curl -s "$RT_BASE_URL/api/v1/campaigns" -H "Authorization: Bearer $RT_API_KEY"

# 2. One campaign, with every post
curl -s "$RT_BASE_URL/api/v1/campaigns/<id>" -H "Authorization: Bearer $RT_API_KEY"
```

That is the whole sync loop: call the list, then call each `id` for its posts. `examples/` has the same loop in shell, Python and Node.

## Authentication

Send your key on every request:

```
Authorization: Bearer <your key>
```

Keep the key server-side. A missing or wrong key returns `401`. If we rotate your key, your campaign IDs stay the same.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/campaigns` | List all your campaigns with headline totals |
| `GET` | `/api/v1/campaigns/{id}` | One campaign with totals and every post |
| `GET` | `/health` | Service check, no key needed |

All responses are JSON and are sent with `Cache-Control: no-store`.

### List campaigns

`GET /api/v1/campaigns`

```json
{
  "campaigns": [
    {
      "id": "0b9f6c2e-5d0a-4a57-9d0e-6a1c1f0f2f11",
      "status": "approved",
      "artist": "Example Artist",
      "song": "Example Song",
      "submitted_at": "2026-11-30T18:00:00+00:00",
      "tracking": {
        "title": "Example Artist - Example Song",
        "start_date": "2026-11-13",
        "post_count": 52,
        "total_views": 683308,
        "total_likes": 107763,
        "source": "api",
        "fetched_at": "2026-11-30T17:54:50.365Z",
        "stale_since": null
      }
    }
  ]
}
```

Campaigns are ordered oldest first. The list carries totals only. Call the campaign by `id` for its posts.

### Get one campaign

`GET /api/v1/campaigns/{id}`

```json
{
  "id": "0b9f6c2e-5d0a-4a57-9d0e-6a1c1f0f2f11",
  "status": "approved",
  "artist": "Example Artist",
  "song": "Example Song",
  "submitted_at": "2026-11-30T18:00:00+00:00",
  "tracking": {
    "title": "Example Artist - Example Song",
    "start_date": "2026-11-13",
    "post_count": 52,
    "total_views": 683308,
    "total_likes": 107763,
    "source": "api",
    "fetched_at": "2026-11-30T17:54:50.365Z",
    "stale_since": null,
    "posts": [
      {
        "url": "https://www.tiktok.com/@creator/video/7708320530117528852",
        "platform": "tiktok",
        "views": 121000,
        "likes": 10300,
        "upload_date": "20261115"
      },
      {
        "url": "https://www.instagram.com/reel/DgQhpmbIx33/",
        "platform": "instagram",
        "views": 73400,
        "likes": 13000,
        "upload_date": "20261114"
      }
    ],
    "top_posts": [
      {
        "url": "https://www.tiktok.com/@creator/video/7708320530117528852",
        "platform": "tiktok",
        "views": 121000,
        "likes": 10300,
        "upload_date": "20261115"
      }
    ]
  }
}
```

`posts` is the full list, sorted by views, highest first. It is not paginated. `top_posts` is the first ten of the same list, for convenience.

## Field reference

### Campaign

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string (UUID) | Stable ID for the campaign in this API. Store it. |
| `status` | string | `approved` for a live campaign |
| `artist`, `song` | string or null | Use these to match the campaign to your own records |
| `submitted_at` | string | ISO 8601, UTC. When the campaign was added to your account. |
| `tracking` | object or null | Results for the campaign. `null` only if results are not available yet. |

### Tracking

| Field | Type | Notes |
| --- | --- | --- |
| `title` | string | Our campaign title |
| `start_date` | string | `YYYY-MM-DD`. Can be empty if no start date is set. |
| `post_count` | integer | Posts counted in this campaign |
| `total_views`, `total_likes` | integer | Sums across the counted posts |
| `source` | string or null | Where the numbers came from. See Freshness. |
| `fetched_at` | string or null | ISO 8601, UTC. When the numbers were read from our tracker. |
| `stale_since` | string or null | ISO 8601, UTC. Set when you are seeing older numbers. See Freshness. |
| `posts` | array | Single-campaign response only. Every post. |
| `top_posts` | array | Single-campaign response only. First ten of `posts`. |

### Post

| Field | Type | Notes |
| --- | --- | --- |
| `url` | string | Public TikTok or Instagram URL with no query string. Use it as the post's unique key. |
| `platform` | string | `tiktok` or `instagram` |
| `views`, `likes` | integer | Current counts |
| `upload_date` | string | `YYYYMMDD`. Can be empty when the post date is unknown. |

## What counts

A campaign counts posts made on or after its `start_date`. Earlier posts on the same sound are left out, and so are posts we have removed from the campaign. `post_count` and the totals cover every counted post. `posts` lists the ones with a public TikTok or Instagram URL, which in practice is all of them.

## Freshness

Numbers are live. Each response tells you how fresh they are.

| `source` | Meaning |
| --- | --- |
| `api` | Read from our tracker. `fetched_at` is the read time. |
| `api_cached` | Our tracker was unreachable, so this is its last good read. `stale_since` is when that read happened. |
| `scraper_fallback` | The campaign is not on the tracker yet. Numbers come from our post scraper. `stale_since` is its last run when we have it. |
| `empty` | No post data yet |

Tracker reads are cached for about five minutes, so polling faster than that returns the same numbers. Every 15 minutes per campaign is plenty for a sync.

## Errors

Errors are JSON with one field:

```json
{ "error": "Invalid API key" }
```

| Status | When |
| --- | --- |
| `401` | Missing or wrong key |
| `403` | The request is not allowed for your key. The API is read-only. |
| `404` | Unknown campaign `id`, or an `id` that is not yours |
| `503` | Service unavailable. Retry with backoff. |

Go by the status code. A malformed path can return a `404` whose body is not JSON.

## Versioning

This is `v1`. We may add fields and endpoints without notice, so ignore fields you do not recognize. Anything that would break you ships under a new version path, with notice.

## Support

Post in the shared Slack channel and tag John. Include the campaign `id`, the time of the request, and the status code you got.
