# Rebuild the sound-to-trackers map once, with 8 workers

`build_sound_to_trackers_map` had no guard against concurrent rebuilds. Every
campaign refresh that found the 10-minute cache expired started its own
20-thread fan-out of `/api/public/<id>?type=sounds`, so several refreshes at
once sent ~120 requests to TidesTracker in the same second. Each waits on
Cobrand's share page (8 s limit) and all of them timed out: 123 public-API 500s
at 11:12 UTC on 2026-12-19 and 117 on 2026-12-20.

A lock now lets one caller rebuild while the others wait and reuse its map,
and the fan-out uses 8 workers like the app's other tracker pools. A new test
starts six callers on an expired cache and checks one rebuild serves all six.
