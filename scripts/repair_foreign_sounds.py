#!/usr/bin/env python3
"""repair_foreign_sounds.py: take another campaign's sound off a campaign, and set aside the posts it pulled in.

A campaign's extra sounds (`additional_sounds`) must never include another campaign's own main sound. Before the
fix in services/scheduler.py + services/matching.py, discovery could add one, and one sound could land on many campaigns.

    python scripts/repair_foreign_sounds.py [--shared ID=SLUG ...] [--skip SLUG ...]           # dry run, writes nothing
    python scripts/repair_foreign_sounds.py [--shared ID=SLUG ...] [--skip SLUG ...] --apply   # one transaction + re-count

The scraper's pinned sounds (`sound_pins`) count too: one pinned to `__none__` belongs to no campaign. One on `__hold__`
is undecided and is left alone.

--shared ID=SLUG: a sound that is no campaign's main sound but was added to many.
--skip SLUG: a campaign that holds other songs' sounds on purpose.

What --apply does, and nothing else:
- removes each foreign sound id from that campaign's `additional_sounds` (its own sounds stay);
- sets aside (dismissed_at/by/reason) an open campaign's matched posts on another campaign's sound, however they were
  matched and whether or not the sound is still listed: a post on another campaign's sound is that campaign's.
  Reversible: clear dismissed_at to restore a post;
- re-runs matching for every touched campaign and every owner, so the owner gets its posts back.
Production data: run --apply only with Eric's or Jake's OK.
"""
import argparse, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

BY = "repair_foreign_sounds"
NOBODY = "__none__"      # sound_pins: proven to belong to no campaign. "__hold__" is undecided, so it is left alone.


def _family(slug):
    # Same rule as sound_heal._round_family (a test holds them equal); not imported, so a dry run loads no app code.
    return re.sub(r"_r(?:ound_)?\d+$", "", slug or "")


def _ids(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    return [str(x).strip() for x in (raw or []) if str(x).strip()]


def pinned(rows):
    """Pure. sound_pins rows (sound id, slug) -> {sound id: its one owner, or NOBODY}. A sound on hold or with several
    allowed campaigns has no single owner, so it is left out."""
    by = {}
    for sid, slug in rows:
        by.setdefault(sid, set()).add(slug)
    return {sid: next(iter(slugs)) for sid, slugs in by.items() if len(slugs) == 1 and slugs != {"__hold__"}}


def owners(campaigns, shared=None, pins=None):
    """Pure: {sound id: the campaign it belongs to}: every main sound (open campaigns win a shared id, then by slug),
    then the pins, plus --shared."""
    main = {}
    for c in sorted(campaigns, key=lambda c: (c.get("completion_status") == "completed", c["slug"])):
        sid = str(c.get("sound_id") or "").strip()
        if sid:
            main.setdefault(sid, c["slug"])
    main = {**(pins or {}), **main}
    main.update(shared or {})
    return main


def _foreign(c, main, sids):
    """The ids in sids that belong to a campaign other than c (another round of the same song is not other)."""
    return {s: main[s] for s in sids if s in main and _family(main[s]) != _family(c["slug"])}


def plan(campaigns, shared=None, skip=(), pins=None):
    """Pure. campaigns: [{"slug", "sound_id", "additional_sounds", "completion_status"}]; shared: {sound id: the one
    slug it belongs to}, for a sound that is nobody's main sound but sits on many campaigns; skip: slugs left alone
    -> {slug: {"keep": [ids], "foreign": {id: owner slug}}} for every open campaign holding another's sound."""
    main = owners(campaigns, shared, pins)
    out = {}
    for c in campaigns:
        if c.get("completion_status") == "completed" or c["slug"] in skip:
            continue
        extras = _ids(c.get("additional_sounds"))
        foreign = _foreign(c, main, extras)
        if foreign:
            out[c["slug"]] = {"keep": [s for s in extras if s not in foreign], "foreign": foreign}
    return out


def strays(campaigns, counts, shared=None, skip=(), pins=None):
    """Pure. counts: [(slug, sound id, live matched posts)] -> {slug: {sound id: (owner, n)}}: an open campaign's posts
    on a sound that belongs to another campaign, whether or not that sound is still listed on it (12-19: the scraper's
    morning guard takes the sound off but leaves its posts counted)."""
    main = owners(campaigns, shared, pins)
    by = {c["slug"]: c for c in campaigns}
    out = {}
    for slug, sid, n in counts:
        c = by.get(slug)
        if not c or c.get("completion_status") == "completed" or slug in skip or not n:
            continue
        if sid == str(c.get("sound_id") or "").strip():
            continue
        for s, o in _foreign(c, main, [sid]).items():
            out.setdefault(slug, {})[s] = (o, n)
    return out


SOUND = "COALESCE(NULLIF(extracted_sound_id, ''), music_id)"


def main_(apply, shared, skip):
    import psycopg2
    conn = psycopg2.connect(os.environ.get("DATABASE_PUBLIC_URL") or os.environ["DATABASE_URL"])
    conn.set_session(readonly=not apply)      # the database itself refuses a write in a dry run
    cur = conn.cursor()
    cur.execute("SELECT id, slug, COALESCE(sound_id, ''), additional_sounds, COALESCE(completion_status, '') FROM campaigns")
    rows = cur.fetchall()
    ids = {r[1]: r[0] for r in rows}
    unknown = sorted(set(shared.values()) - set(ids))
    if unknown:
        sys.exit(f"--shared names no campaign: {unknown}")
    camps = [{"slug": r[1], "sound_id": r[2], "additional_sounds": r[3], "completion_status": r[4]} for r in rows]
    cur.execute("SELECT sound_id, slug FROM sound_pins")
    pins = pinned(cur.fetchall())
    fixes = plan(camps, shared, skip, pins)
    cur.execute(f"""SELECT ca.slug, {SOUND}, count(*) FROM matched_videos mv JOIN campaigns ca ON ca.id = mv.campaign_id
                     WHERE mv.dismissed_at IS NULL AND {SOUND} = ANY(%s) GROUP BY 1, 2""", (list(owners(camps, shared, pins)),))
    posts = strays(camps, cur.fetchall(), shared, skip, pins)
    for slug in sorted(set(fixes) | set(posts)):
        parts = []
        if slug in fixes:
            parts.append("remove " + ", ".join(f"{s} (belongs to {o})" for s, o in fixes[slug]["foreign"].items()))
        if slug in posts:
            parts.append("set aside " + ", ".join(f"{n} on {s} (belongs to {o})" for s, (o, n) in posts[slug].items()))
        print(f"{slug}: " + "; ".join(parts))
    total = sum(n for p in posts.values() for _, n in p.values())
    print(f"TOTAL: {len(fixes)} campaign(s) lose a sound, {len(posts)} campaign(s) have {total} post(s) to set aside"
          + ("" if apply else "  [dry run: nothing written]"))
    if not apply or not (fixes or posts):
        return
    with conn:
        for slug, f in fixes.items():
            cur.execute("UPDATE campaigns SET additional_sounds = %s::jsonb WHERE id = %s", (json.dumps(f["keep"]), ids[slug]))
        for slug, p in posts.items():
            cur.execute(f"""UPDATE matched_videos SET dismissed_at = now(), dismissed_by = %s, dismissed_reason = %s
                             WHERE campaign_id = %s AND dismissed_at IS NULL AND {SOUND} = ANY(%s)""",
                        (BY, "on another campaign's sound (" + ", ".join(f"{s}={o}" for s, (o, _) in p.items())
                         + "). Reversible: clear dismissed_at.", ids[slug], list(p)))
    from campaign_manager.services.scheduler import run_campaign_refresh
    again = sorted(set(fixes) | set(posts) | {o for p in posts.values() for o, _ in p.values()}
                   | {o for f in fixes.values() for o in f["foreign"].values()} - {NOBODY})
    print("written. re-counting:", ", ".join(again))
    try:
        run_campaign_refresh(only_slugs=again)
    except Exception as exc:      # the writes stand; only the count is late
        sys.exit(f"the writes are done but the re-count failed ({type(exc).__name__}: {exc}); the next scheduled refresh "
                 f"re-counts, or run run_campaign_refresh(only_slugs={again!r})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write (production data: needs Eric's or Jake's OK)")
    ap.add_argument("--shared", action="append", default=[], metavar="ID=SLUG")
    ap.add_argument("--skip", action="append", default=[], metavar="SLUG")
    a = ap.parse_args()
    bad = [x for x in a.shared if not re.fullmatch(r"\d{10,}=\S+", x)]
    if bad:
        ap.error(f"--shared wants SOUNDID=SLUG, got {bad}")
    main_(a.apply, dict(x.split("=", 1) for x in a.shared), set(a.skip))
