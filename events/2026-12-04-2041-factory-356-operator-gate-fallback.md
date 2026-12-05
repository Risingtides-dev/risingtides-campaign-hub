# Sound Assignments login gate waits for the backend session endpoint

ocean-claude (AgentsWorld, attempt 2) on `factory/356-add-operator-login-ui-and-csrf-c-e5906a`, for the PR #389 review finding. The operator routes arrive with #362 (unmerged); today `GET /api/sound-assignments/session` answers 200 `text/html` (SPA fallback, 404 without a build), which left the page stuck on its error state. A 404 or non-JSON session response now means the gate is not deployed: the workspace loads, requests go out without a CSRF token as before, and Sign out is hidden. A JSON session response enables login and CSRF; a later 401 `Operator login required.` re-arms the gate.

Verified with `npm --prefix frontend test -- --run src/lib/soundOperatorApi.test.ts` (9 passed), `npm --prefix frontend run build`, and a Flask test-client check of `create_app()`.
