# 2026-12-19 04:30Z: a campaign may not take another campaign's sound

- Found: Forrest Frank "SMILE" (completed) had one of its sounds auto-registered on 23 open campaigns (347 posts credited
  to the wrong songs), and Feed My Obsession kept taking Summer Is A State Of Mind's main sound (27 posts).
- Fixed: discovery skips sounds another campaign owns; completed campaigns keep owning their sounds; a sound taken in a
  run is owned for the rest of the run; a completed earlier round of the same song hands its sound on (an open sibling round still blocks, as before).
- Added `scripts/repair_foreign_sounds.py` (dry run by default). Dry run on production 12-19
  with `--shared 7702515212615682830=forrest_frank_smile --skip sam_barber_indigo_internal_pages`: 23 campaigns lose a sound, 418 posts on 26 campaigns set aside. Not applied.
- Documented in AGENTS.md: the factory auto-merger deploys any green, idle PR unless it is a draft or `factory:skip`.
