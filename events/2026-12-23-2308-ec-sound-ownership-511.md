time: [23:08] [23-12-26] UTC
agent: [claude-code (Opus 5.6)]
worktree: [hub511]
issue: [520, closed PR 511]
type: [fix]
area: [scheduler, sound-discovery, repair script]

Outcome: Ported what closed PR 511 still had over main, on top of 512, 516 and 518. A completed campaign keeps owning its sounds; a sound taken during a run is owned for the rest of that run; rounds of the same song (`_round_N` or `_rN`) may share a sound, open rounds included (518 blocked an open sibling round). New: a sound that passes the second-sound rule for two or more songs in one run is added to none and named once as `sound_fits_several_campaigns`. A run scoped to some campaigns adds no second sound, because it reads only their creators and cannot compare; the next full run does. `scripts/repair_foreign_sounds.py` is ported and now opens a read-only session unless `--apply` is given. PR 511's change to matching.py was dropped: 512 already added `blocked_ids`.

Verification: all 17 test files that touch the scheduler, sounds or matching: 269 passed, 3 skipped (need PostgreSQL). The new tests fail without the change. Dry run on production over a read-only session, with one `--shared` and one `--skip`: 522 posts on 24 campaigns would be set aside, none of them on that campaign's own tracker. Without the `--skip`, 119 good posts on one campaign would go too, so always pass it; the exact command is with Eric.

Limits: not merged, deployed or applied. The full suite was not run. The script also uses `sound_pins`: a sound pinned to `__none__` comes off every campaign; one on `__hold__` is undecided and stays (about 20 posts).
