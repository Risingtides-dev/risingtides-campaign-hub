# Cap the background tracker refresh at 8 concurrent fetches

`campaign_stats._refresh_trackers_sync` started one thread per stale tracker.
When the cached trackers expired together it sent the whole fleet to
TidesTracker's `/api/public/<id>` in the same second; on 2026-12-19 at
11:12 UTC that produced 123 simultaneous requests, all of which timed out
upstream at Cobrand and returned 500.

The pool is now `min(REFRESH_MAX_WORKERS, len(tracker_ids))` with
`REFRESH_MAX_WORKERS = 8`, matching the other tracker pools in this app and the
Rust hub. A new test checks every tracker is still fetched and cached and the
peak concurrency never exceeds the cap.
