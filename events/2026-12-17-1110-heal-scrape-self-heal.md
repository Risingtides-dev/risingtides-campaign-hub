# 2026-12-17 11:10 EST — booked-account self-heal

- Agent: Claude (hub builder), worktree `~/ec-work/hub-builder-heal` on the Mac Studio, branch `heal/scrape-self-heal`.
- Type: fix + feature. Area: campaign refresh scraper, account identity, campaign page.
- Observed: the 12-17 09:37 run reported @flowxedit10, @su4vi3d and @thoughtswithred as `auth_required`. All three are live. Two were renamed (@su4vi3d is now @rawdinii, @flowxedit10 is now @flowxedit_fx; proven by TikTok's post pages for posts we hold). @thoughtswithred kept its handle, but its profile page answers 10221; `yt-dlp tiktokuser:<secUid>` lists its posts.
- Outcome: permanent ids per booked account, correct failure labels, a per-account fallback chain (handle, permanent id, capped Apify, phone queue), a booking-time check, and a watchdog that only escalates dead ends. The booked handle (payout key) is never rewritten.
- Verification: full `python -m pytest -q` on the Studio (2020 passed, 15 skipped); 8 of the new tests fail on the previous labels and merge code; a read-only live check read all three accounts by permanent id.
- Limits: not merged, deployed or live-verified at the time of writing. Slack delivery from the Studio needs `SLACK_BOT_TOKEN` and `SLACK_CRON_CHANNEL` in its env; otherwise alerts are in the cron summary and run report. The phone queue has no consumer until the burner-phone worker uses `scripts/phone_recovery_queue.py`.
