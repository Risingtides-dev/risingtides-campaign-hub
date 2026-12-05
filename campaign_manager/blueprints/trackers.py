"""TidesTracker API endpoints.

Trackers themselves live in TidesTracker (Supabase). This blueprint:
  - Reads the live tracker list from the TidesTracker API
  - Maintains a local "folder" overlay (groups + tracker→group assignments)
  - Forwards POSTs to TidesTracker so creation goes through one place
"""
from __future__ import annotations

import hmac
import logging
import os
import re
from uuid import UUID

from flask import Blueprint, current_app, jsonify, request

_log = logging.getLogger(__name__)

from campaign_manager import db as _db
from campaign_manager.services.tidestracker import (
    TidesTrackerError,
    create_tracker_campaign,
    list_tracker_campaigns,
    set_tracker_display_name,
    tracker_url_for,
)

trackers_bp = Blueprint("trackers", __name__)

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _require_db():
    if not _db.is_active():
        return jsonify({"error": "Database not configured. Trackers require Postgres."}), 503
    return None


def _check_write_key():
    key = (os.environ.get("HUB_WRITE_KEY") or "").strip()
    if not key:
        return jsonify({"error": "tracker rename not configured", "code": "rename_unconfigured"}), 503
    supplied = request.headers.get("X-Hub-Write-Key", "")
    if not hmac.compare_digest(supplied.encode("utf-8", errors="replace"), key.encode()):
        return jsonify({"error": "X-Hub-Write-Key required", "code": "unauthorized"}), 401
    return None


def _slugify(text: str) -> str:
    text = (text or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "tracker"


def _resolve_tracker_display_name(tracker_id: str, campaign_slug: str) -> str:
    """Best-effort display name for a tracker about to be linked.

    Tries the live TidesTracker name first (the authoritative label users
    see in TidesTracker itself). Falls back to the Campaign Hub campaign
    title so the row is never empty. Used by ``update_tracker`` to seed
    ``tracker_names`` atomically with link creation (RTA-41).

    Any failure short-circuits to "" — link creation must not be blocked
    by a TidesTracker outage, even though it means the row will be skipped
    in the same-transaction upsert. Emits a ``logger.warning`` when this
    happens so the soft-fail is visible in prod logs rather than silent.
    The next link edit or the backfill script will fill in the gap.
    """
    tid = (tracker_id or "").strip()
    slug = (campaign_slug or "").strip()
    if not tid:
        return ""

    tracker_api_error: str | None = None

    # 1. TidesTracker is the source of truth. Prefer display_name (effective
    # name) over the canonical name when seeding tracker_names.
    try:
        for t in list_tracker_campaigns():
            if (t.get("id") or "") == tid:
                name = (t.get("display_name") or "").strip() or (t.get("name") or "").strip()
                if name:
                    return name
                break
    except TidesTrackerError as e:
        tracker_api_error = str(e)

    # 2. Fallback: the Campaign Hub campaign title.
    if slug:
        c = _db.get_campaign(slug)
        if c:
            title = (c.get("title") or c.get("name") or "").strip()
            if title:
                return title

    # Both sources exhausted — link will commit without a tracker_names
    # row. Backfill or the next link edit closes the gap, but log it so
    # the soft-fail is visible.
    _log.warning(
        "tracker_names not populated for tracker_id=%s (campaign_slug=%s): "
        "no TidesTracker name (%s), no campaign title fallback",
        tid,
        slug or "<none>",
        tracker_api_error or "no match in tracker list",
    )
    return ""


def _hydrate(
    tracker: dict,
    assignments: dict,
    names: dict,
    campaign_links: dict,
    campaigns_by_slug: dict,
    tracker_to_suggestions: dict,
    archives: dict,
) -> dict:
    """Convert a TidesTracker API row into the shape the frontend expects.

    `tracker_to_suggestions` maps tracker_id -> list of suggested campaigns
    (slug + title) whose sound IDs overlap with this tracker's sounds.
    Surfaces "you should probably link this tracker to <campaign>" in the UI.

    `archives` maps tracker_id -> archived_at datetime for soft-deleted trackers.
    """
    tid = tracker.get("id") or ""
    original_name = tracker.get("name") or ""
    revision = tracker.get("display_name_override_revision")
    upstream_override = tracker.get("display_name_override")
    display_name = names.get(tid) or original_name
    # A positive revision also covers a cleared override.
    if (type(revision) is int and revision > 0) or (revision is None and upstream_override):
        display_name = tracker.get("display_name") or upstream_override or original_name
    linked_slug = campaign_links.get(tid)
    campaign_obj = campaigns_by_slug.get(linked_slug) if linked_slug else None
    archived_at = archives.get(tid)
    return {
        "id": tid,
        "name": display_name,
        "original_name": original_name,
        "slug": tracker.get("slug") or "",
        "cobrand_share_url": tracker.get("cobrand_share_link") or "",
        "tracker_url": tracker_url_for(tid),
        "is_active": bool(tracker.get("is_active", True)),
        "created_at": tracker.get("created_at") or "",
        "client": tracker.get("client") or None,
        "group_id": assignments.get(tid),
        "campaign_slug": linked_slug or None,
        "campaign": campaign_obj,
        "auto_suggested_campaigns": tracker_to_suggestions.get(tid, []),
        "archived_at": archived_at.isoformat() if archived_at else None,
    }


# ---------------------------------------------------------------------------
# Trackers (live from TidesTracker, with local group overlay)
# ---------------------------------------------------------------------------

@trackers_bp.get("/api/trackers")
def list_trackers():
    err = _require_db()
    if err:
        return err
    try:
        raw = list_tracker_campaigns()
    except TidesTrackerError as e:
        return jsonify({"error": str(e)}), e.status_code

    assignments = _db.get_tracker_assignments()
    names = _db.get_tracker_names()
    campaign_links = _db.get_tracker_campaign_links()
    archives = _db.get_tracker_archives()
    all_campaigns = _db.list_campaigns()
    campaigns_by_slug = {
        c.get("slug"): {
            "slug": c.get("slug"),
            "title": c.get("title") or c.get("name") or "",
        }
        for c in all_campaigns
        if c.get("slug")
    }

    # Build sound-ID auto-suggestions: tracker_id -> [{slug, title, matched_sound_ids}]
    # Only consider active campaigns that aren't completed.
    # CAMP-50: pre-resolve manual_links + archived_tids once and thread them
    # through `find_trackers_for_campaign` so the loop body does no DB work.
    tracker_to_suggestions: dict = {}
    try:
        from campaign_manager.services.tracker_discovery import (
            find_trackers_for_campaign,
        )
        archived_tids = set(archives.keys())
        for c in all_campaigns:
            if (c.get("completion_status") or "") == "completed":
                continue
            if (c.get("status") or "") != "active":
                continue
            slug = c.get("slug") or ""
            title = c.get("title") or c.get("name") or slug
            for hit in find_trackers_for_campaign(
                c,
                manual_links=campaign_links,
                archived_tids=archived_tids,
            ):
                # Only surface auto-detected (sound_id) hits as suggestions
                # — manual links are already reflected in `campaign_slug`.
                if hit.get("link_source") == "manual":
                    continue
                tid = hit.get("tracker_id") or ""
                if not tid:
                    continue
                tracker_to_suggestions.setdefault(tid, []).append({
                    "slug": slug,
                    "title": title,
                    "matched_sound_ids": hit.get("matched_sound_ids", []),
                })
    except Exception:
        # Discovery is non-critical — don't fail the trackers list if it errors
        tracker_to_suggestions = {}

    trackers = [
        _hydrate(
            t,
            assignments,
            names,
            campaign_links,
            campaigns_by_slug,
            tracker_to_suggestions,
            archives,
        )
        for t in raw
    ]

    # Hide archived (soft-deleted) trackers unless explicitly requested.
    # Pass ?include_archived=true to surface them (for an "Archived" view).
    include_archived = (request.args.get("include_archived") or "").lower() in (
        "1",
        "true",
        "yes",
    )
    if not include_archived:
        trackers = [t for t in trackers if not t.get("archived_at")]

    group_id_raw = request.args.get("group_id")
    if group_id_raw == "none":
        trackers = [t for t in trackers if t["group_id"] is None]
    elif group_id_raw and group_id_raw.isdigit():
        gid = int(group_id_raw)
        trackers = [t for t in trackers if t["group_id"] == gid]

    return jsonify(trackers)


@trackers_bp.post("/api/trackers")
def create_tracker():
    err = _require_db()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    cobrand_share_url = (data.get("cobrand_share_url") or "").strip()
    name = (data.get("name") or "").strip() or cobrand_share_url
    group_id_raw = data.get("group_id")

    if not cobrand_share_url:
        return jsonify({"error": "cobrand_share_url is required"}), 400

    try:
        tracker_id, tracker_url = create_tracker_campaign(
            name=name,
            slug=_slugify(name),
            cobrand_share_url=cobrand_share_url,
        )
    except TidesTrackerError as e:
        return jsonify({"error": str(e)}), e.status_code

    group_id = None
    if group_id_raw not in (None, "", "null"):
        try:
            group_id = int(group_id_raw)
        except (TypeError, ValueError):
            group_id = None

    if group_id is not None and tracker_id:
        _db.set_tracker_assignment(tracker_id, group_id)

    return jsonify({
        "ok": True,
        "tracker": {
            "id": tracker_id,
            "name": name,
            "cobrand_share_url": cobrand_share_url,
            "tracker_url": tracker_url,
            "group_id": group_id,
        },
    }), 201


@trackers_bp.patch("/api/trackers/<tracker_id>")
def update_tracker(tracker_id: str):
    """Update a tracker's local group or campaign link, or rename it upstream.

    Renaming requires the server-only HUB_WRITE_KEY in X-Hub-Write-Key and
    must not be mixed with group_id or campaign_slug changes.  The name is
    written to TidesTracker via a CAS PATCH and confirmed by an authenticated
    GET before the local cache is updated.  Browser rename remains unavailable.
    """
    err = _require_db()
    if err:
        return err
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    response: dict = {"ok": True, "id": tracker_id}

    has_name = "name" in data
    has_other = "group_id" in data or "campaign_slug" in data

    if has_name:
        if has_other:
            return jsonify({"error": "name must not be combined with group_id or campaign_slug"}), 400
        auth_err = _check_write_key()
        if auth_err:
            return auth_err

        name_raw = data["name"]
        if name_raw is None or (isinstance(name_raw, str) and not name_raw.strip()):
            target_name: str | None = None
        elif not isinstance(name_raw, str):
            return jsonify({"error": "name must be a string or null"}), 400
        elif len(name_raw.strip()) > 255:
            return jsonify({"error": "name must be at most 255 characters"}), 400
        elif _CTRL_RE.search(name_raw):
            return jsonify({"error": "name contains control characters"}), 400
        else:
            target_name = name_raw.strip()

        try:
            confirmed = set_tracker_display_name(tracker_id, target_name)
        except TidesTrackerError as e:
            return jsonify({"error": str(e)}), e.status_code

        confirmed_id = confirmed["uuid"]
        cache_value = target_name if target_name is not None else confirmed["canonical_name"]
        try:
            _db.set_tracker_name(confirmed_id, cache_value)
        except Exception as exc:
            _log.error("tracker rename cache write failed for %s: %s", confirmed_id, exc)
            return jsonify({
                "error": "upstream rename succeeded but local cache write failed",
                "code": "cache_write_failed",
            }), 503

        response["id"] = confirmed_id
        response["name"] = confirmed["effective_name"]
        return jsonify(response)

    if not has_other:
        return jsonify({"error": "No updatable fields supplied"}), 400
    try:
        tracker_id = str(UUID(tracker_id.strip()))
    except ValueError:
        return jsonify({"error": "tracker_id must be a UUID"}), 400

    # Stage the normalized response fields before applying either overlay.
    response["id"] = tracker_id
    if "group_id" in data:
        gid_raw = data["group_id"]
        if gid_raw in (None, "", "null"):
            response["group_id"] = None
        else:
            try:
                if type(gid_raw) not in (int, str):
                    raise ValueError
                gid = int(gid_raw)
                if not -(2**31) <= gid < 2**31:
                    raise ValueError
            except ValueError:
                return jsonify({"error": "group_id must be an integer or null"}), 400
            response["group_id"] = gid

    if "campaign_slug" in data:
        slug_raw = data["campaign_slug"]
        if slug_raw in (None, "", "null"):
            response["campaign_slug"] = None
        else:
            if not isinstance(slug_raw, str):
                return jsonify({"error": "campaign_slug must be a string or null"}), 400
            slug = slug_raw.strip()
            if len(slug) > 255 or re.search(r"[\x00\ud800-\udfff]", slug):
                return jsonify({"error": "invalid campaign_slug"}), 400
            response["campaign_slug"] = slug or None

    if "group_id" in response:
        _db.set_tracker_assignment(tracker_id, response["group_id"])
    if "campaign_slug" in response:
        slug = response["campaign_slug"]
        display_name = _resolve_tracker_display_name(tracker_id, slug) if slug else None
        _db.set_tracker_campaign_link(tracker_id, slug, display_name=display_name)
    return jsonify(response)


@trackers_bp.delete("/api/trackers/<tracker_id>")
def archive_tracker_endpoint(tracker_id: str):
    """Soft-delete (archive) a tracker.

    Trackers themselves live in TidesTracker and we don't want to hard-delete
    them remotely — a typo'd duplicate just gets hidden from Campaign Hub by
    recording an archive timestamp here. POST `/restore` to undo.
    """
    err = _require_db()
    if err:
        return err
    if not _db.archive_tracker(tracker_id):
        return jsonify({"error": "tracker_id is required"}), 400
    return jsonify({"ok": True, "id": tracker_id, "archived": True})


@trackers_bp.post("/api/trackers/<tracker_id>/restore")
def restore_tracker_endpoint(tracker_id: str):
    """Un-archive a previously soft-deleted tracker."""
    err = _require_db()
    if err:
        return err
    _db.unarchive_tracker(tracker_id)  # idempotent: no-op if not archived
    return jsonify({"ok": True, "id": tracker_id, "archived": False})


# ---------------------------------------------------------------------------
# Tracker groups (local-only)
# ---------------------------------------------------------------------------

@trackers_bp.get("/api/tracker-groups")
def list_tracker_groups():
    err = _require_db()
    if err:
        return err
    return jsonify(_db.list_tracker_groups())


@trackers_bp.post("/api/tracker-groups")
def create_tracker_group():
    err = _require_db()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    slug = (data.get("slug") or _slugify(title)).strip().lower()
    # Guard the cast — a non-numeric sort_order should be a clean 400, not an
    # unhandled 500 (mirrors update_tracker's guarded parse).
    try:
        sort_order = int(data.get("sort_order") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "sort_order must be an integer"}), 400
    if not title:
        return jsonify({"error": "title is required"}), 400

    group = _db.create_tracker_group(slug, title, sort_order=sort_order)
    if not group:
        return jsonify({"error": f"Group '{slug}' already exists or is invalid"}), 409
    return jsonify(group), 201


@trackers_bp.delete("/api/tracker-groups/<int:group_id>")
def delete_tracker_group(group_id: int):
    err = _require_db()
    if err:
        return err
    if not _db.delete_tracker_group(group_id):
        return jsonify({"error": "Group not found"}), 404
    return jsonify({"ok": True})

# ---------------------------------------------------------------------------
# Delivery status backfill (CAMP-STATUS)
# ---------------------------------------------------------------------------

@trackers_bp.post("/api/trackers/sync-status")
def sync_tracker_status():
    """Push every linked campaign's delivery status to its tracker.

    "Linked" means either source: campaigns.tracker_campaign_id, or a
    tracker_campaign_links row made on the Trackers page. Reading only the
    column left 93 finished campaigns' pages saying "in progress".

    The per-save hook in `edit_campaign` keeps status current going forward,
    but the ~278 trackers that already exist have never been told. This
    walks them once. Safe to re-run: it writes the same value every time.

    A tracker named by more than one campaign is pushed once, and is only
    complete when every campaign naming it is finished. Pushing each
    campaign's own value from different threads would leave the client's
    badge on whichever request happened to land last.

    Concurrent, because it is one PATCH per tracker and a serial walk would
    approach the request timeout the way the library refresh did.
    """
    from concurrent.futures import ThreadPoolExecutor

    from campaign_manager.services.tidestracker import (
        TRACKER_STATUS_COMPLETE,
        TRACKER_STATUS_IN_PROGRESS,
        set_tracker_status,
        tracker_status_for,
    )

    err = _require_db()
    if err:
        return err

    status_by_slug: dict = {}
    statuses_by_tracker: dict = {}
    for meta in _db.list_campaigns():
        status = tracker_status_for(meta.get("completion_status", "none"))
        slug = meta.get("slug") or ""
        if slug:
            status_by_slug[slug] = status
        tracker_id = (meta.get("tracker_campaign_id") or "").strip()
        if tracker_id:
            statuses_by_tracker.setdefault(tracker_id, set()).add(status)
    # A manual link to a campaign that no longer exists has no status to
    # report, so it is left alone rather than guessed at.
    for tracker_id, slug in _db.get_tracker_campaign_links().items():
        tracker_id = (tracker_id or "").strip()
        status = status_by_slug.get(slug)
        if tracker_id and status:
            statuses_by_tracker.setdefault(tracker_id, set()).add(status)

    conflicts = sum(1 for seen in statuses_by_tracker.values() if len(seen) > 1)
    targets = [
        (
            tracker_id,
            TRACKER_STATUS_COMPLETE
            if seen == {TRACKER_STATUS_COMPLETE}
            else TRACKER_STATUS_IN_PROGRESS,
        )
        for tracker_id, seen in statuses_by_tracker.items()
    ]

    if not targets:
        return jsonify(
            {"ok": True, "pushed": 0, "failed": 0, "total": 0, "conflicts": 0}
        )

    # Pool threads start without a Flask application context, and
    # set_tracker_status reads its config from current_app. Without the real
    # app handed in, every push raised before sending and this route reported
    # the whole fleet as failed.
    app = current_app._get_current_object()

    def push(item):
        tracker_id, status = item
        try:
            with app.app_context():
                return set_tracker_status(tracker_id, status)
        except Exception:
            _log.exception("tracker status backfill push crashed for %s", tracker_id)
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(push, targets))

    pushed = sum(1 for ok in results if ok)
    failed = len(results) - pushed
    _log.info(
        "tracker status backfill: pushed=%d failed=%d total=%d conflicts=%d",
        pushed, failed, len(results), conflicts,
    )
    return jsonify({
        "ok": True,
        "pushed": pushed,
        "failed": failed,
        "total": len(results),
        "conflicts": conflicts,
    })

