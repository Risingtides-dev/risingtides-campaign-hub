# 2026-12-17 14:20 — Upstream shape contracts for tracker and Cobrand

What happened: FAILURES #23 said upstream changes (Hub columns, tracker paging, Cobrand) broke things silently. The tracker and Cobrand parsers defaulted missing fields to empty lists and zeros, so a renamed field read as "nothing there" or as one page.

Change: each answer is checked for the fields the code reads; a changed shape is refused as unknown and alerted (`hub-contract-*`), and clears on the next clean run. Recorded shapes run in CI. The schema check before a scrape now covers only the 13 tables the scrape uses.

Checks: live answers on 12-17 all pass (8 trackers both paths, 4 Cobrand share pages and submission lists). New tests fail on the old code.
