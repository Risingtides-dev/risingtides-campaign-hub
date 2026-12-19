#!/usr/bin/env python3
"""repair_foreign_sounds.py: take another campaign's sound off a campaign, and set aside the posts it pulled in.

A campaign's extra sounds (`additional_sounds`) must never include another campaign's own main sound. Before the
fix in services/scheduler.py + services/matching.py, discovery could add one (12-19: Forrest Frank "SMILE"'s sound
on 23 open campaigns, 347 posts; Summer Is A State Of Mind's sound on Feed My Obsession, 27 posts).

    python scripts/repair_foreign_sounds.py [--shared ID=SLUG ...] [--skip SLUG ...]           # dry run, writes nothing
    python scripts/repair_foreign_sounds.py [--shared ID=SLUG ...] [--skip SLUG ...] --apply   # one transaction + re-count

--shared ID=SLUG: a sound that is no campaign's main sound but was added to many (12-19: 7702515212615682830 =
forrest_frank_smile). --skip SLUG: a campaign that holds other songs' sounds on purpose.

What --apply does, and nothing else:
- removes each foreign sound id from that campaign's `additional_sounds` (its own sounds stay);
- sets aside (dismissed_at/by/reason) that campaign's matched posts on the foreign sound, however they were matched:
  a post on another campaign's sound is that campaign's. Reversible: clear dismissed_at to restore a post;
- re-runs matching for every touched campaign and every owner, so the owner gets its posts back.
Production data: run --apply only with Eric's or Jake's OK.
"""
import argparse, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

BY = "repair_foreign_sounds"


def _ids(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    return [str(x).strip() for x in (raw or []) if str(x).strip()]


def plan(campaigns, shared=None, skip=()):
    """Pure. campaigns: [{"slug", "sound_id", "additional_sounds", "completion_status"}]; shared: {sound id: the one
    slug it belongs to}, for a sound that is nobody's main sound but sits on many campaigns; skip: slugs left alone
    -> {slug: {"keep": [ids], "foreign": {id: owner slug}}} for every open campaign holding another's sound."""
    main = {}
    for c in campaigns:
        sid = str(c.get("sound_id") or "").strip()
        if sid:
            main.setdefault(sid, c["slug"])
    main.update(shared or {})
    out = {}
    for c in campaigns:
        if c.get("completion_status") == "completed" or c["slug"] in skip:
            continue
        extras = _ids(c.get("additional_sounds"))
        foreign = {s: main[s] for s in extras if s in main and main[s] != c["slug"]}
        if foreign:
            out[c["slug"]] = {"keep": [s for s in extras if s not in foreign], "foreign": foreign}
    return out


def main_(apply, shared, skip):
    import psycopg2
    conn = psycopg2.connect(os.environ.get("DATABASE_PUBLIC_URL") or os.environ["DATABASE_URL"])
    cur = conn.cursor()
    cur.execute("SELECT id, slug, COALESCE(sound_id, ''), additional_sounds, COALESCE(completion_status, '') FROM campaigns")
    rows = cur.fetchall()
    ids = {r[1]: r[0] for r in rows}
    fixes = plan([{"slug": r[1], "sound_id": r[2], "additional_sounds": r[3], "completion_status": r[4]} for r in rows], shared, skip)
    unknown = sorted(set(shared.values()) - set(ids))
    if unknown:
        sys.exit(f"--shared names no campaign: {unknown}")
    total = 0
    for slug, f in sorted(fixes.items()):
        cur.execute("""SELECT count(*) FROM matched_videos WHERE campaign_id = %s AND dismissed_at IS NULL
                         AND COALESCE(NULLIF(extracted_sound_id, ''), music_id) = ANY(%s)""",
                    (ids[slug], list(f["foreign"])))
        n = cur.fetchone()[0]
        total += n
        owners = ", ".join(f"{s} (belongs to {o})" for s, o in f["foreign"].items())
        print(f"{slug}: remove {owners}; set aside {n} post(s)")
    print(f"TOTAL: {len(fixes)} campaign(s), {total} post(s) to set aside" + ("" if apply else "  [dry run: nothing written]"))
    if not apply or not fixes:
        return
    with conn:
        for slug, f in fixes.items():
            cur.execute("UPDATE campaigns SET additional_sounds = %s::jsonb WHERE id = %s", (json.dumps(f["keep"]), ids[slug]))
            cur.execute("""UPDATE matched_videos SET dismissed_at = now(), dismissed_by = %s,
                               dismissed_reason = %s
                             WHERE campaign_id = %s AND dismissed_at IS NULL
                               AND COALESCE(NULLIF(extracted_sound_id, ''), music_id) = ANY(%s)""",
                        (BY, "on another campaign's main sound (" + ", ".join(f"{s}={o}" for s, o in f["foreign"].items())
                         + "). Reversible: clear dismissed_at.", ids[slug], list(f["foreign"])))
    from campaign_manager.services.scheduler import run_campaign_refresh
    again = sorted(set(fixes) | {o for f in fixes.values() for o in f["foreign"].values()})
    print("re-counting:", ", ".join(again))
    run_campaign_refresh(only_slugs=again)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write (production data: needs Eric's or Jake's OK)")
    ap.add_argument("--shared", action="append", default=[], metavar="ID=SLUG")
    ap.add_argument("--skip", action="append", default=[], metavar="SLUG")
    a = ap.parse_args()
    main_(a.apply, dict(x.split("=", 1) for x in a.shared), set(a.skip))
