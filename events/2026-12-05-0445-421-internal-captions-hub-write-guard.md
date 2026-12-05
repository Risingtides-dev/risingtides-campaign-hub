# 421: Make internal caption writes fail closed with the Hub write key

`PUT /api/campaign/<slug>/internal-captions` replaced its optional inline key
check with `hub_write_guard()` via `@require_hub_write_key`. The route now fails
closed: 503 when `HUB_WRITE_KEY` is absent or shorter than 32 characters, 429
after 10 per-IP failures within 600 seconds, 401 for a wrong or missing header.
Authentication runs before CRM writes or database updates, matching every other
guarded route. AGENTS.md captions contract updated. Tests updated to use keyed
`client` and `anon_client` fixtures and cover unconfigured, missing-header, and
wrong-header cases.
