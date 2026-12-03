time: [05:30] [03-12-26] EST
agent: [codex]
worktree: [336-7ed7d2]
type: [conflict resolution]
area: [outreach]

Resolved PR #336 against the ManyChat decommission already on main. Kept
`/outreach/mark-sent` and its required recipient list, kept the send and
webhook routes retired, and carried over the PR's no-drafts error and copy
guidance. Added regressions for the no-drafts response, draft preservation, and
copying and confirming a personalized offer.

The focused CampaignOutreach test passed with local Vitest 2.1.9 and a temporary
config. Focused ESLint reported zero errors and four existing warnings. Python
compilation and `git diff --check HEAD` passed. The backend pytest command
stopped during collection because SQLAlchemy was unavailable. Registry access
also blocked installation of the locked frontend dependencies. The sandbox
denied Git index writes, so the resolved files are available in the working
tree. Release verification remains with AgentsWorld.
