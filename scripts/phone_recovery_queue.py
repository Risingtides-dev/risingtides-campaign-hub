#!/usr/bin/env python3
"""Phone recovery queue: the hook a phone worker uses to read accounts.

The campaign scrape queues every booked account it could not read any other
way (status ``pending``). A phone worker:

    status                       one status line, then exits
    claim --worker NAME [--limit N]
                                 prints the claimed jobs as JSON
    complete JOB_ID --videos FILE.json
                                 FILE is a JSON list of posts:
                                 {"url", "timestamp" (ISO 8601), "views",
                                  "likes", "song", "artist", "music_id"}
    complete JOB_ID --failed private|deleted|unknown

The next campaign scrape uses the posts (tier ``phone``) and clears the
account's alert; a ``private`` or ``deleted`` failure escalates once to a
person with the one action needed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    claim = sub.add_parser("claim")
    claim.add_argument("--worker", required=True)
    claim.add_argument("--limit", type=int, default=5)
    done = sub.add_parser("complete")
    done.add_argument("job_id", type=int)
    group = done.add_mutually_exclusive_group(required=True)
    group.add_argument("--videos", type=Path)
    group.add_argument("--failed", choices=("private", "deleted", "unknown"))
    args = parser.parse_args(argv)

    from scripts.pi_active_campaigns_scrape import load_local_env
    load_local_env()
    from campaign_manager import db as _db
    from campaign_manager.services import account_health as ah

    _db.init(reconcile_schema=False)
    if args.cmd == "status":
        print(ah.phone_queue_status()["line"])
        return 0
    if args.cmd == "claim":
        print(json.dumps(ah.claim_phone_jobs(args.worker, args.limit), indent=2))
        return 0
    videos = None
    if args.videos is not None:
        videos = json.loads(args.videos.read_text(encoding="utf-8"))
        if not isinstance(videos, list):
            print("videos file must hold a JSON list", file=sys.stderr)
            return 2
    try:
        print(json.dumps(ah.complete_phone_job(
            args.job_id, videos=videos, failure_label=args.failed or "",
        ), indent=2))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
