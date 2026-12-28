"""Posts removed from a campaign stay out of that campaign.

One place decides what a post's identity is and whether it was removed.
Identity is (platform, post id), never the URL: the same post shows up with
another username form, a query string, or ``/photo/`` instead of ``/video/``.
A removal covers one campaign; the same post may still run in another.

Every Hub code path that sends links to Cobrand, or hands a person links to
paste there, calls ``filter_for_upload`` right before it does so. Lists that
only show posts hide the ones ``removed_keys`` positively matches.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from campaign_manager import db as _db
from campaign_manager.models import CampaignRemovedPost
from campaign_manager.utils.helpers import _ambiguous_post_ref

log = logging.getLogger(__name__)

PostKey = Tuple[Optional[str], Optional[str]]
NO_KEY: PostKey = (None, None)

# The numeric id after /video/ or /photo/, under any username form (or none).
_TIKTOK_PATH = re.compile(r"/(?:video|photo)/(\d{1,64})(?:/|$)")
# The shortcode after /p/, /reel/, /reels/ or /tv/, with an optional username first.
_INSTAGRAM_PATH = re.compile(r"^/(?:[^/]+/)?(?:p|reels?|tv)/([A-Za-z0-9_-]{1,64})(?:/|$)")


def post_key(url) -> PostKey:
    """(platform, post_id) of a post URL, or (None, None) when it has none.

    No network: an unresolved short link (vm.tiktok.com/..., tiktok.com/t/...)
    has no readable id and returns (None, None).
    """
    if not isinstance(url, str):
        return NO_KEY
    raw = url.strip()
    try:
        parts = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        return NO_KEY
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        match = _TIKTOK_PATH.search(parts.path)
        return ("tiktok", match.group(1)) if match else NO_KEY
    if host == "instagram.com" or host.endswith(".instagram.com"):
        # /reels/audio/<id> is a sound page, not a post.
        if parts.path.startswith("/reels/audio/"):
            return NO_KEY
        match = _INSTAGRAM_PATH.match(parts.path)
        return ("instagram", match.group(1)) if match else NO_KEY
    return NO_KEY


def removed_keys(session, campaign_ids: Iterable[int]) -> Dict[int, Set[PostKey]]:
    """Active removals for each campaign id asked for (empty set when none)."""
    out: Dict[int, Set[PostKey]] = {cid: set() for cid in campaign_ids}
    if not out:
        return out
    rows = (
        session.query(
            CampaignRemovedPost.campaign_id,
            CampaignRemovedPost.platform,
            CampaignRemovedPost.post_id,
        )
        .filter(CampaignRemovedPost.campaign_id.in_(list(out)))
        .filter(CampaignRemovedPost.restored_at.is_(None))
        .all()
    )
    for campaign_id, platform, post_id in rows:
        out[campaign_id].add((platform, post_id))
    return out


def removed_for_slug(slug: str) -> Set[PostKey]:
    """Active removals for one campaign, by slug.

    Empty for an unknown slug, and in file mode (no database, so no removals).
    """
    campaign_id = _db.get_campaign_id(slug) if _db.is_active() else None
    if campaign_id is None:
        return set()
    with _db.get_session() as s:
        return removed_keys(s, [campaign_id])[campaign_id]


def filter_for_upload(campaign_id: int, urls: Iterable[str], path: str) -> Tuple[List[str], List[str]]:
    """Split links into (allowed, skipped) right before they go toward Cobrand.

    Skipped: a post removed from this campaign, and a link with no readable
    post id (it cannot be shown that it was not removed). Each skip is logged
    with the campaign, the calling ``path`` and the reason. A failed read
    raises, so the caller sends nothing.
    """
    with _db.get_session() as s:
        removed = removed_keys(s, [campaign_id])[campaign_id]
    allowed: List[str] = []
    skipped: List[str] = []
    for url in urls:
        key = post_key(url)
        if key == NO_KEY:
            # Never log the raw URL: it may carry query tokens.
            reason, ref = "no readable post id", _ambiguous_post_ref({"url": url})
        elif key in removed:
            reason, ref = "removed from this campaign", f"{key[0]}:{key[1]}"
        else:
            allowed.append(url)
            continue
        skipped.append(url)
        log.warning("removed-posts: %s skipped a link for campaign %s: %s (%s)",
                    path, campaign_id, reason, ref)
    return allowed, skipped


def list_removed(campaign_id: int) -> List[Dict]:
    """Active removals for one campaign, newest first."""
    with _db.get_session() as s:
        rows = (
            s.query(CampaignRemovedPost)
            .filter_by(campaign_id=campaign_id)
            .filter(CampaignRemovedPost.restored_at.is_(None))
            .order_by(CampaignRemovedPost.removed_at.desc(), CampaignRemovedPost.id.desc())
            .all()
        )
        return [row.to_dict() for row in rows]


def restore(campaign_id: int, removed_post_id: int, restored_by: str = "") -> Optional[Dict]:
    """Let a removed post back into its campaign. The row is kept as a record.

    Returns the row, or None when this campaign has no such removal. Restoring
    twice changes nothing the second time.
    """
    with _db.get_session() as s:
        row = (
            s.query(CampaignRemovedPost)
            .filter_by(id=removed_post_id, campaign_id=campaign_id)
            .first()
        )
        if row is None:
            return None
        if row.restored_at is None:
            row.restored_at = datetime.now(timezone.utc).replace(tzinfo=None)
            row.restored_by = restored_by
            s.commit()
            log.info("removed-posts: restored %s:%s to campaign %s by %r",
                     row.platform, row.post_id, campaign_id, restored_by)
        return row.to_dict()
