# Report each ambiguous round post once per process

`video_in_round` warned "Matched post … has no owned sound identity after a
partial round boundary" on every evaluation. The campaigns list re-evaluates
every stored match each minute, so the same posts were logged dozens of times
per millisecond and the replica hit Railway's 500 logs/s limit ("Messages
dropped: 40" at 14:26 UTC on 2026-12-19), which can hide real errors.

Each post reference is now warned once per process (a set capped at 10 000
entries, cleared when full). Filtering is unchanged. A new test checks five
evaluations of the same post log it once.
