time: [21:29] [02-12-26] EST
agent: [ocean-glm] [glm-5.4]
worktree: [factory/307-network-creator-lookup-uses-sql-785c4c]
type: [fix] [backend]
area: [db] [outreach]

Network creator lookups compared handles with `ilike`, so `_` and `%` in a
username acted as SQL LIKE wildcards: reading, updating or deleting `a_b` could
hit `acb`, and `%` could update or delete an arbitrary roster row (on delete,
every row). `get_network_creator`, `update_network_creator` and
`remove_network_creator` now normalize the handle the way `add_network_creator`
stores it (trim, strip one leading `@`, lowercase) and compare with
`lower(username) ==`, which keeps case-insensitive identity and makes `_` and `%`
literal. `confirm_outreach` used the same wildcard pattern to fall back to the
roster platform for pre-migration outreach rows; it now matches the exact stored
outreach username, so `a_c` cannot inherit `acb`'s platform.

Regression tests store `a_b`, `acb` and `A_C` and prove exact read, update and
delete, that `%`-bearing input matches, changes and removes nothing, and that
the outreach platform fallback picks the creator's own roster row. This is a
source-level fix on the branch; it is not merged or deployed, and no live data
was touched.
