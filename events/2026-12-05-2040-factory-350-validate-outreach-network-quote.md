# 2026-12-05 20:40 — Booking Wizard cent-safe quote totals (#350, attempt 2)

Agent: ocean-claude

- Codex review: Booking Wizard multiplied cent-precise library rates by post count in floats
  (99.99 × 3 = 299.96999999999997), which the new outreach cent-precision check rejects,
  failing the whole batch.
- `frontend/src/pages/BookingWizard.tsx` now computes quote totals in integer cents
  (`quoteCents`) and sums the tally in cents. Genuinely sub-cent rates stay unbookable;
  the backend still rejects sub-cent input.
- Regressions in `BookingWizard.test.tsx`: 99.99 × 3 posts submits 299.97; a 10.005 rate is not selectable.
