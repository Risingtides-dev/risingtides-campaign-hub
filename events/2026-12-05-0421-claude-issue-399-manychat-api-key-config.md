time: [04:21] [05-12-26] UTC
agent: [codex] [codex]
worktree: [claude/issue-399-manychat-api-key-config] (401-727f23)
type: [conflict resolution]
area: [backend]

Resolved PR #401's competing ManyChat configuration tests using one isolated
subprocess helper that checks both Config and Flask configuration. Preserved
the unset default, configured key, and verbatim whitespace cases. Removed the
redundant environment-variable assignment left by the automatic merge,
retaining the server-side key definition already on main.

Verification: `.factory-scratch/tmp/venv/bin/python -m pytest -q tests/backend/test_config_manychat_key.py` — 3 passed. Backend CI defines no separate formatter or linter. Full-suite CI and deployment remain pending.
