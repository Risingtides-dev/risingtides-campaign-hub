time: [22:15] [04-12-26] UTC
agent: [ocean-claude (claude-code/claude-sonnet-5-5)]
worktree: [factory/399-load-the-manychat-api-key-into-f-83b17c]
issue: [399]
type: [feature] [config]
area: [campaign_manager/config]

Outcome: `Config.MANYCHAT_API_KEY` now reads the `MANYCHAT_API_KEY` environment variable with an empty-string default, preserved verbatim and kept server-side, so a deployment can supply the provider credential through Flask configuration. No delivery route and no live credential.

Verification: `python -m pytest -q tests/backend/test_config_manychat_key.py tests/backend/test_config_secret_key.py`.

Limits: Not merged or deployed; nothing consumes the key yet.
