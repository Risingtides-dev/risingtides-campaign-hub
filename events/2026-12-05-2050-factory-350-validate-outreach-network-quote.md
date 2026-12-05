# 2026-12-05 20:50 — factory/350-validate-outreach-network-quote (attempt 3)

Agent: ocean-claude

- Codex review: the Booking Wizard's relative sub-cent tolerance grew with the price, so `quoteCents(5000.005, 3)` was accepted as 1500003 cents.
- Moved `quoteCents` to `frontend/src/lib/quote.ts` and replaced the tolerance with an exact round-trip check (`Math.round(rate * 100) / 100 === rate`), which tolerates only float representation noise at any magnitude.
- Added unit coverage for large sub-cent rates (5000.005, 123456.785) and large cent-exact rates.
- Verified: `npx vitest run src/pages/BookingWizard.test.tsx`, eslint, `tsc -b`, `git diff --check`.
