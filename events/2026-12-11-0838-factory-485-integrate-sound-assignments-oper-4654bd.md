time: [08:38] [11-12-26] UTC
agent: [grok (grok-4.7) on studio]
worktree: [factory/485-integrate-sound-assignments-oper-4654bd]
issue: [485]
type: [fix]
area: [sound-assignments]

Outcome: The operator login client, session gate, CSRF handling and missing-endpoint fallback are already on main in #389 (`2e1be4e`). The dev proxy was the integration gap. Vite's string shorthand sets `changeOrigin`, so a browser request to the Sound Assignments API arrived at Flask with Host `127.0.0.1:5055` and the browser's Origin. Flask compares Origin to `http(s)://Host`, so login, logout and writes failed the same-origin check. The proxy is now an object targeted at `http://127.0.0.1:5055` with `changeOrigin: false`, still limited to `/api/sound-assignments` paths. Origin is forwarded unchanged.

Verification: before the fix, a Vite dev server and a test listener on 127.0.0.1:5055 recorded Host `127.0.0.1:5055` with Origin `http://127.0.0.1:5173` for `/api/sound-assignments/session`; `/api/campaigns` and `/api/sound-assignments-extra` were not proxied. After the fix, `npm --prefix frontend test -- src/lib/soundOperatorApi.test.ts src/lib/soundAssignmentsDevProxy.test.ts src/pages/SoundAssignments.session.test.tsx --maxWorkers=2` passed 13 tests. A signed-out page calls only `/session`, login mounts the workspace, a reload recovers the CSRF token onto the write, logout and a 401 `Operator login required.` return to the password form, and an HTML session fallback hides Sign out. `npm --prefix frontend run build` passed, and eslint on the changed TypeScript files reported no issues. `git diff --check` passed. No backend code or production configuration changed.

Release limitations: no production credentials, trusted proxy configuration, database storage or deployment verified or changed. The proxy change applies to the Vite dev server only.
