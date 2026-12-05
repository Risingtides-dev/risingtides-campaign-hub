# Event: Prefer revisioned TidesTracker names (#346)

- **Time** 2026-12-04 20:21 EST
- **Agent** codex on studio
- **Worktree** risingtides-campaign-hub-346-39a4cf, attempt 1
- **Type** Behavior fix
- **Area** Tracker list and link seeds

Revisioned upstream names and clears take precedence over Hub labels. New links seed the upstream display name with a campaign-title fallback.
`python -m pytest -q tests/backend/test_tracker_name_reads.py tests/backend/test_tracker_names_population.py` passed all 22 tests using mocked upstream responses. Live behavior remains unverified.
