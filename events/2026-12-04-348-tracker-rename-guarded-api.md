## 2026-12-04 — Tracker rename via guarded TidesTracker API (#348)

`PATCH /api/trackers/<id>` now accepts `{"name": ...}` guarded by `X-Hub-Write-Key`.
Renames flow through `set_tracker_display_name` (CAS PATCH + confirm GET, fail-closed on ambiguity).
Browser rename remains unavailable pending operator credential distribution.
