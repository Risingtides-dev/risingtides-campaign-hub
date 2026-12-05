time: [23:21] [04-12-26] UTC
agent: [ocean-claude (claude-sonnet-5-5)]
issue: [356]
type: [chore] [frontend]
area: [sound-assignments]

Resolved the merge conflict between PR #358 (operator login UI and CSRF client
for Sound Assignments) and main.

Main already ships the operator client (`frontend/src/lib/soundOperatorApi.ts`
with `soundOperatorApi`, `operatorSession`, `operatorLogin`, `operatorLogout`,
`operatorLoginAvailable`, `SOUND_OPERATOR_EXPIRED`), its tests, the login gate
in `frontend/src/pages/SoundAssignments.tsx` and the dev proxy in
`frontend/vite.config.ts`. It also handles a Hub without a session endpoint and
stale-session races. The four conflicted files take main's version unchanged;
the PR's simpler `api`-based client is dropped as a duplicate.

Verification: `cd frontend && npm test -- --run src/lib/soundOperatorApi.test.ts`
passes (9 tests); `npx tsc --noEmit` clean.
