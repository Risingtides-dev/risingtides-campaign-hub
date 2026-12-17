# 2026-12-17 13:00 — Scraper failure classes fixed in hub code

What happened: the 12-17 audit (FAILURES.md) listed failure classes for the hub scraper. This change fixes the hub-owned ones with code that repairs itself: campaign sounds (#1), date parsing (#5), stored counts (#9), run status and stale TikTok reads (#11, #4), database refusals (#13), the scrape lock (#18), link hand-off (#19), schema drift (#23), boot DDL waits (#24) and a finished-campaign guard (#26). Hub alerts now use the Studio's escalate.sh road.

Same day: the first live run on #499 failed with "scrape job lock connection lost" (lock session idle ~9.7 minutes). #500 added a 60 s lock heartbeat and TCP keepalives; the proof run at 12:05 completed (160/160 accounts, 0 errors).

Checks: full suite on the Mac Studio, new tests fail on the old code, Qwen 4 and ds41u reviews checked at the source. Prod schema drift check read-only: none.
