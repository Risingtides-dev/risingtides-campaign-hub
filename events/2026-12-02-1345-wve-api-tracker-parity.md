time: [13:45] [02-12-26] EST
agent: [claude] [opus 5.5]
worktree: [cc/wve-api-tracker-parity]
type: [bug-report]
area: [backend] [testing]

WVE reported the client API listing 91 of the Turnpike tracker's 186 posts with 726K views against the tracker's 2.59M. Two causes. The report built its post list from the scraper's matched videos and only overlaid tracker numbers onto them, so posts the scraper never found were missing and scraper matches the tracker excludes were counted. The overlay also never matched: the scraper stores www.tiktok.com URLs, the tracker returns tiktok.com, and campaign_stats._normalize_url kept the www. All four WVE campaigns were affected.

Fix: when the tracker answered (api or api_cached), build_report uses the tracker's posts as the post list; the scraper list is used only without a tracker. _normalize_url now strips a leading www, which also repairs the overlay on the staff campaign pages. The tracker parser reads published_at, so every post carries an upload date. New regression tests fail on the old code. Full suite 1326 passed, 11 skipped. Ran the patched code over the live tracker payloads for all four campaigns: posts and views equal the tracker exactly (Turnpike 186 / 2,593,613; Slow Down 313 / 5,867,574; Same Same Sun 51 / 4,765,279; Culture Wars 56 / 6,370,049), every post dated.
