time: [03:03] [05-12-26] UTC
agent: [claude] [claude-sonnet-4-6]
worktree: [claude/issue-399-manychat-api-key-config]
type: [config]
area: [backend]

Added `Config.MANYCHAT_API_KEY` to `campaign_manager/config.py` — reads `MANYCHAT_API_KEY` env var with an empty-string default, consistent with other optional provider keys (`ANTHROPIC_API_KEY`, `APIFY_API_TOKEN`). Added `tests/backend/test_config_manychat_key.py` covering the unset default and a synthetic configured value, following the pattern from `test_config_secret_key.py`. All 6 tests (2 new + 4 existing secret-key tests) pass. Part of #380 (issue #399).
