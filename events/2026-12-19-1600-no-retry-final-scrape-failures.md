# Do not retry scrape failures a second read cannot change

The campaign-refresh scrape retried every TikTok failure except
`invalid_account` after a 5-10 s pause. For hidden, missing, renamed, private
or restricted profiles the second yt-dlp run gives the same answer, so each
such creator cost two full runs (two "[profile_hidden]" errors ~15 s apart per
creator in the 11:44-11:50 UTC pass on 2026-12-19).

Those reasons are now final on the first failure. Rate limits, blocks,
timeouts, empty output and unknown failures still get one retry. The
account-health pass still settles hidden profiles.
