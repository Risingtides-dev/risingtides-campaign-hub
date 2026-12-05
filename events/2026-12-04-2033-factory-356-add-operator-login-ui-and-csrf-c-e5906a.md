# Sound Assignments operator login

On 2026-12-04 at 20:33 EST, codex updated Sound Assignments on worktree `356-e5906a` for issue #356.

The frontend checks the operator session, asks for the operator password when needed, and offers sign-out. Sound Assignments requests use same-origin cookies and an in-memory CSRF token. The Vite dev proxy forwards only the Sound Assignments routes to Flask on port 5055.

Seven client tests passed with `npm --prefix frontend test -- --run src/lib/soundOperatorApi.test.ts --config "$TMPDIR/vitest-config-356.mjs"` using cached Vitest 2.1.9 and a temporary Node test config. The changed-file ESLint check returned zero errors and the same two hook dependency warnings as the base page. A TypeScript check of the client and test and a scope check of the Vite proxy rule passed.

The repository test configuration and `npm --prefix frontend run build` remain unverified because the lockfile dependencies could not be installed from the offline cache. Browser integration requires the operator endpoints from #355. The #355 session endpoint returns only the authentication flag, so a page reload asks for the password again unless the backend supplies a CSRF token.
