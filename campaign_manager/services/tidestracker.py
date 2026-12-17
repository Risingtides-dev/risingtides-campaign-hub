"""TidesTracker API client.
See also: services/tides_tracker.py — public-API stats pipeline client + cron pull.

Talks to the TidesTracker service via its `/api/campaigns` endpoint.
TidesTracker is the source of truth for tracker data; Campaign Hub only
maintains a local "folder" overlay (groups + assignments).
"""
from __future__ import annotations

import logging
import os
from typing import Dict, List, Optional, Tuple

import requests as _requests
from flask import current_app, has_app_context

log = logging.getLogger(__name__)


class TidesTrackerError(Exception):
    """Raised when the TidesTracker API call fails or is unconfigured."""

    def __init__(self, message: str, status_code: int = 502, existing_id: str = ""):
        super().__init__(message)
        self.status_code = status_code
        # 409 from create: the id of the tracker that already follows this Cobrand promotion.
        self.existing_id = existing_id


# Pinned to the canonical TidesTracker domain so the integration can't
# silently break when a Vercel subdomain alias drifts to an old build.
# Env var overrides only for dev/staging.
TIDESTRACKER_PUBLIC_URL = "https://risingtides-tracker.com/"
TIDESTRACKER_DEFAULT_API = "https://risingtides-tracker.com/api"


def _setting(name: str) -> str:
    # Background jobs (the scheduler thread, the Studio's second executor) run without a Flask app
    # context; the app config reads these same environment variables (config.py).
    if has_app_context():
        return current_app.config.get(name, "") or ""
    return os.environ.get(name, "")


def _config() -> Tuple[str, str, str]:
    api = _setting("TIDESTRACKER_API_URL") or TIDESTRACKER_DEFAULT_API
    key = _setting("TIDESTRACKER_SERVICE_KEY")
    base = _setting("TIDESTRACKER_BASE_URL") or TIDESTRACKER_PUBLIC_URL
    if not key:
        raise TidesTrackerError(
            "TidesTracker not configured. Set TIDESTRACKER_SERVICE_KEY.",
            status_code=500,
        )
    # Force the canonical domain even if a stale env var still points at the
    # raw Vercel subdomain — that subdomain has historically pinned to old
    # deployments and missed feature deploys.
    if "frontend-tidestracker.vercel.app" in api:
        api = TIDESTRACKER_DEFAULT_API
    return api, key, base


def tracker_url_for(tracker_id: str) -> str:
    """Public deep link to a specific tracker.

    TidesTracker exposes auth-free public dashboards at /<uuid>
    (see api/public/[campaignId].ts on the TidesTracker side), so the
    UUID itself is the access token.
    """
    if not tracker_id:
        return ""
    return f"{TIDESTRACKER_PUBLIC_URL.rstrip('/')}/{tracker_id}"


# Stale tracker_url values stored on campaigns point at the raw Vercel
# subdomain, which pins to old deployments and breaks "View Tracker" links.
_STALE_TRACKER_HOSTS = (
    "frontend-tidestracker.vercel.app",
    "tidestracker.vercel.app",
)


def canonicalize_tracker_url(url: str) -> str:
    """Force a stored tracker_url onto the canonical domain, preserving the
    UUID path. Stored values historically baked in the stale Vercel host;
    "View Tracker" must always resolve to the live dashboard. No-op for
    already-canonical or empty URLs.
    """
    if not url:
        return ""
    for stale in _STALE_TRACKER_HOSTS:
        if stale in url:
            # keep the path (the UUID) after the host, swap the host
            tail = url.split(stale, 1)[1].lstrip("/")
            # No UUID after the host → don't manufacture a bare dashboard-root
            # link (that's a different broken link). Leave it untouched.
            if not tail:
                return url
            return f"{TIDESTRACKER_PUBLIC_URL.rstrip('/')}/{tail}"
    return url


def create_tracker_campaign(
    name: str,
    slug: str,
    cobrand_share_url: str,
    client_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Call the TidesTracker API to create a campaign.

    Returns (tracker_campaign_id, tracker_url).
    Raises TidesTrackerError on configuration issues or HTTP failure.
    """
    api, key, base = _config()

    if not cobrand_share_url:
        raise TidesTrackerError("cobrand_share_url is required", status_code=400)

    try:
        resp = _requests.post(
            f"{api}/campaigns",
            json={
                "name": name,
                "slug": slug,
                "cobrand_share_link": cobrand_share_url,
                "client_id": client_id,
            },
            headers={
                "Content-Type": "application/json",
                "x-service-key": key,
            },
            timeout=15,
        )
        if resp.status_code == 409:
            # TidesTracker keeps one active tracker per Cobrand promotion and names it in the reply.
            try:
                body = resp.json()
            except ValueError:
                body = {}
            body = body if isinstance(body, dict) else {}
            existing = body.get("existing")
            existing_id = existing.get("id") if isinstance(existing, dict) else ""
            raise TidesTrackerError(
                str(body.get("error") or "This Cobrand promotion is already tracked"),
                status_code=409,
                existing_id=existing_id if isinstance(existing_id, str) else "",
            )
        resp.raise_for_status()
        result = resp.json()
    except _requests.RequestException as e:
        raise TidesTrackerError(f"Failed to create tracker: {e}", status_code=502)

    tracker_campaign_id = (result.get("campaign") or {}).get("id", "") or ""
    tracker_url = f"{base.rstrip('/')}/{tracker_campaign_id}" if base and tracker_campaign_id else ""
    return tracker_campaign_id, tracker_url


def normalize_video_url(url: str) -> str:
    """Normalize a TikTok/IG URL for cross-system comparison.

    Scraper stores URLs as `https://www.tiktok.com/@user/video/<id>`.
    TidesTracker public API returns `https://tiktok.com/@user/video/<id>` (no www).
    Lowercase, strip www, strip trailing slash. The video ID at the end is
    the real join key — everything before it is normalized.
    """
    if not url:
        return ""
    u = url.strip().lower()
    if u.startswith("https://www."):
        u = "https://" + u[len("https://www."):]
    elif u.startswith("http://www."):
        u = "http://" + u[len("http://www."):]
    if u.endswith("/"):
        u = u[:-1]
    # Drop query strings — they don't change which video this is
    if "?" in u:
        u = u.split("?", 1)[0]
    return u


def extract_video_id(url: str) -> str:
    """Pull the trailing numeric video ID out of a TikTok URL.

    Used as a backup join key in case URL normalization differs in
    unexpected ways (mobile vs web URLs, redirects, etc.).
    """
    if not url:
        return ""
    import re
    m = re.search(r"/video/(\d+)", url)
    return m.group(1) if m else ""


# Per-tracker cache for the public submissions list.
# In-process, 5-minute TTL — saves hammering risingtides-tracker.com on
# every cron run. Cron runs once daily so we mostly miss the cache, but
# the manual refresh button + Scrape Tasks queue may hit the same tracker
# multiple times in a session.
import time as _time
_tracker_videos_cache: Dict[str, Tuple[float, Dict]] = {}
_TRACKER_CACHE_TTL = 300  # seconds


def get_tracked_videos(tracker_id: str, force: bool = False) -> Dict:
    """Fetch the list of videos already submitted to Cobrand for this tracker.

    Returns a dict:
        {
            "ok": bool,
            "tracker_id": str,
            "fetched_at": iso str,
            "count": int,
            "urls": Set[str]      # normalized URLs
            "video_ids": Set[str] # numeric video IDs (backup join key)
            "raw_videos": List[Dict]  # full payload from TidesTracker
        }

    Hits the auth-free TidesTracker public endpoint:
        GET https://risingtides-tracker.com/api/public/<tracker_id>

    Returns ok=False if tracker_id is missing, the request fails, or the
    payload doesn't contain a videos array. Callers should treat that as
    "we don't know what's in Cobrand for this campaign — show all matches
    in the queue conservatively."
    """
    if not tracker_id:
        return {
            "ok": False, "tracker_id": "", "count": 0,
            "urls": set(), "video_ids": set(), "raw_videos": [],
            "error": "no tracker_id",
        }

    now = _time.time()
    if not force:
        cached = _tracker_videos_cache.get(tracker_id)
        if cached and (now - cached[0]) < _TRACKER_CACHE_TTL:
            return cached[1]

    url = f"{TIDESTRACKER_PUBLIC_URL.rstrip('/')}/api/public/{tracker_id}"
    try:
        payload, videos = _fetch_all_tracked_pages(url)
    except Exception as e:
        result = {
            "ok": False, "tracker_id": tracker_id, "count": 0,
            "urls": set(), "video_ids": set(), "raw_videos": [],
            "error": str(e),
        }
        # Don't cache failures — retry next call. A partial list is treated as
        # a failure too: under-reporting what's in Cobrand re-queues posts.
        return result

    urls: set = set()
    vids: set = set()
    for v in videos:
        u = v.get("video_url") or ""
        if u:
            urls.add(normalize_video_url(u))
            vid = extract_video_id(u)
            if vid:
                vids.add(vid)

    result = {
        "ok": True,
        "tracker_id": tracker_id,
        "fetched_at": payload.get("fetched_at") or "",
        "count": len(videos),
        "urls": urls,
        "video_ids": vids,
        "raw_videos": videos,
    }
    _tracker_videos_cache[tracker_id] = (now, result)
    return result


# The public endpoint returns at most 100 videos per response plus a
# `next_cursor` (2026-12). 200 pages = 20k videos, far past any campaign.
_TRACKER_MAX_PAGES = 200


def _fetch_all_tracked_pages(url: str) -> Tuple[Dict, List[Dict]]:
    """Follow `next_cursor` across every page. Returns (first_payload, videos).

    Raises on any failed page, a repeated cursor, or too many pages, so the
    caller never mistakes a truncated list for the full one.
    """
    videos: List[Dict] = []
    first: Dict = {}
    cursor = ""
    seen: set = set()
    for _ in range(_TRACKER_MAX_PAGES):
        params = {"cursor": cursor} if cursor else None
        resp = _requests.get(url, params=params, timeout=15,
                             headers={"Accept": "application/json"})
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("tracker response was not a JSON object")
        from campaign_manager.services import contracts
        contracts.check("tidestracker_public", contracts.tracker_page(payload))
        if not first:
            first = payload
        videos.extend(payload.get("videos") or [])
        cursor = str(payload.get("next_cursor") or "").strip()
        if not cursor:
            return first, videos
        if cursor in seen:
            raise ValueError(f"next_cursor repeated after {len(videos)} videos")
        seen.add(cursor)
    raise ValueError(f"more than {_TRACKER_MAX_PAGES} pages; stopped at {len(videos)} videos")


def is_video_tracked(tracker_id: str, video_url: str) -> bool:
    """Return True if this video URL is already submitted to Cobrand for
    the given tracker. Uses normalized URL match first, video-ID match as
    a fallback for edge cases (mobile URLs, etc.).

    If tracker_id is missing or the public fetch fails, returns False —
    we conservatively let the link show up in the queue rather than hide it.
    """
    if not tracker_id or not video_url:
        return False
    cache = get_tracked_videos(tracker_id)
    if not cache["ok"]:
        return False
    norm = normalize_video_url(video_url)
    if norm in cache["urls"]:
        return True
    vid = extract_video_id(video_url)
    if vid and vid in cache["video_ids"]:
        return True
    return False


def list_tracker_campaigns(client_id: Optional[str] = None) -> List[Dict]:
    """Fetch all active campaigns from TidesTracker via the service-key API.

    Returns the raw list of campaign dicts as returned by the API:
        [{ id, client_id, name, slug, cobrand_share_link, is_active,
           created_at, client: { id, name, slug } | None }, ...]
    """
    api, key, _base = _config()

    params = {}
    if client_id:
        params["client_id"] = client_id

    try:
        resp = _requests.get(
            f"{api}/campaigns",
            headers={"x-service-key": key},
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        result = resp.json()
    except _requests.RequestException as e:
        raise TidesTrackerError(f"Failed to list trackers: {e}", status_code=502)

    return result.get("campaigns") or []

# Campaign Hub owns delivery status — it is where a campaign gets marked
# complete — and pushes it to TidesTracker so the client-facing report can
# show a badge. Deliberately status-only: tracker *names* sync from Cobrand
# on the TidesTracker side, and a second writer would fight that sync.
TRACKER_STATUS_IN_PROGRESS = "in_progress"
TRACKER_STATUS_COMPLETE = "complete"


def tracker_status_for(completion_status: str) -> str:
    """Map a Hub completion_status onto the tracker's public badge.

    The Hub distinguishes "none" (booked nothing yet) from "booked", but a
    client only cares whether their campaign is still running or finished,
    so both collapse to in_progress.
    """
    return (
        TRACKER_STATUS_COMPLETE
        if (completion_status or "").strip().lower() == "completed"
        else TRACKER_STATUS_IN_PROGRESS
    )


def _campaign_detail(tracker_id: str) -> dict:
    """GET /campaigns/<uuid> and validate the response.

    Returns {uuid, canonical_name, display_name_override, effective_name, revision}.
    Raises TidesTrackerError on bad input, HTTP error, redirect, or validation failure.
    """
    tid = (tracker_id or "").strip()
    try:
        from uuid import UUID as _UUID
        canonical_id = str(_UUID(tid)).lower()
    except (ValueError, AttributeError):
        raise TidesTrackerError(f"invalid tracker UUID: {tid!r}", status_code=400)

    api, key, _base = _config()
    try:
        resp = _requests.get(f"{api}/campaigns/{canonical_id}",
                             headers={"x-service-key": key}, timeout=15,
                             allow_redirects=False)
        if resp.is_redirect:
            raise TidesTrackerError("unexpected redirect from tracker API", status_code=502)
        resp.raise_for_status()
        c = (resp.json().get("campaign") or resp.json() or {})
    except TidesTrackerError:
        raise
    except _requests.RequestException as e:
        raise TidesTrackerError(f"tracker detail failed: {e}", status_code=502)

    if (c.get("id") or "").strip().lower() != canonical_id:
        raise TidesTrackerError("tracker API: UUID mismatch", status_code=502)
    canonical_name = (c.get("name") or "").strip()
    if not canonical_name:
        raise TidesTrackerError("tracker API: blank canonical name", status_code=502)
    raw_ov = c.get("display_name_override")
    override = (str(raw_ov).strip() or None) if raw_ov is not None else None
    try:
        revision = int(c.get("revision"))  # type: ignore[arg-type]
        if revision < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise TidesTrackerError("tracker API: invalid revision", status_code=502)
    return {"uuid": canonical_id, "canonical_name": canonical_name,
            "display_name_override": override,
            "effective_name": override or canonical_name, "revision": revision}


def set_tracker_display_name(tracker_id: str, name: Optional[str]) -> dict:
    """Set or clear display_name_override via CAS PATCH + confirm GET.

    Returns the confirmed state dict. Raises TidesTrackerError(409) on conflict.
    Never replays the PATCH; ambiguous outcomes are reconciled and fail closed.
    """
    before = _campaign_detail(tracker_id)
    canonical_id = before["uuid"]
    target: Optional[str] = (name or "").strip() or None
    if target == before["display_name_override"]:
        return before

    api, key, _base = _config()
    ambiguous = False
    try:
        resp = _requests.patch(
            f"{api}/campaigns/{canonical_id}",
            json={"display_name_override": target, "expected_revision": before["revision"]},
            headers={"Content-Type": "application/json", "x-service-key": key},
            timeout=15, allow_redirects=False,
        )
        if resp.is_redirect:
            raise TidesTrackerError("unexpected redirect on PATCH", status_code=502)
        if resp.status_code == 409:
            raise TidesTrackerError("tracker rename conflict", status_code=409)
        ambiguous = resp.status_code >= 500
        if not ambiguous:
            resp.raise_for_status()
    except TidesTrackerError:
        raise
    except _requests.Timeout:
        ambiguous = True
    except _requests.RequestException as e:
        raise TidesTrackerError(f"tracker PATCH failed: {e}", status_code=502)

    after = _campaign_detail(canonical_id)
    if ambiguous and after["display_name_override"] != target:
        raise TidesTrackerError("tracker rename: ambiguous outcome unconfirmed", status_code=502)
    if after["revision"] <= before["revision"]:
        raise TidesTrackerError("tracker rename: revision did not advance", status_code=502)
    if after["effective_name"] != (target or after["canonical_name"]):
        raise TidesTrackerError("tracker rename: effective name mismatch", status_code=502)
    return after


def set_tracker_status(tracker_id: str, status: Optional[str]) -> bool:
    """PATCH a tracker's delivery status. Returns True when it landed.

    Best-effort by design: this runs inside the request that saves a
    campaign, and TidesTracker being down must not fail the save. A missed
    push self-heals on the next edit or backfill, and the badge simply shows
    its previous value in the meantime.
    """
    tid = (tracker_id or "").strip()
    if not tid:
        return False
    if status is not None and status not in (
        TRACKER_STATUS_IN_PROGRESS, TRACKER_STATUS_COMPLETE
    ):
        raise ValueError(f"Invalid tracker status: {status!r}")

    try:
        api, key, _base = _config()
    except TidesTrackerError as e:
        log.warning("tracker status push skipped — not configured: %s", e)
        return False

    try:
        resp = _requests.patch(
            f"{api}/campaigns/{tid}",
            json={"status": status},
            headers={"Content-Type": "application/json", "x-service-key": key},
            timeout=10,
        )
        resp.raise_for_status()
    except _requests.RequestException as e:
        log.warning("tracker status push failed for %s: %s", tid, e)
        return False

    return True
