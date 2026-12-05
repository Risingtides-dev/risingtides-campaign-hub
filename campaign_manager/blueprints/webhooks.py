"""Webhook endpoints for external integrations."""
import hmac
import os
import time
from datetime import datetime

from flask import Blueprint, jsonify, request

from campaign_manager import db as _db
from campaign_manager.utils.helpers import slugify, extract_sound_id

webhooks_bp = Blueprint("webhooks", __name__, url_prefix="/api/webhooks")

# Scheduled sync follows at most this many linked CRM pages per tick, and starts
# no new page read once the follow-up pass has run this long. The cursor is the
# slug of the last page attempted; the next tick resumes after it. Manual syncs
# ignore all three and walk the whole roster.
_CRM_FOLLOWUP_BATCH = 20
_CRM_FOLLOWUP_BUDGET_SECONDS = 30
_crm_followup_cursor = ""
_crm_clock = time.monotonic


def _notion_webhook_denied():
    """Return a denial response tuple if the Notion webhook secret check fails.

    Returns (response, status_code) when the request should be rejected,
    or None when it should proceed.
    """
    secret = (os.environ.get("NOTION_WEBHOOK_SECRET") or "").strip()
    if len(secret) < 32:
        return jsonify({"error": "Notion webhook not configured", "code": "notion_webhook_unconfigured"}), 503
    caller = request.headers.get("X-Notion-Webhook-Secret", "")
    if not hmac.compare_digest(secret.encode(), caller.encode()):
        return jsonify({"error": "Unauthorized", "code": "unauthorized"}), 401
    return None


@webhooks_bp.post("/slack/sounds")
def slack_active_sounds():
    """Post active campaign TikTok sound URLs to the #campaign-sounds Slack channel.

    Can be triggered manually via API call or wired into the daily scheduler.
    Uses the existing Slack bot to post — no additional Slack app setup needed.
    """
    import os
    from campaign_manager.services.slack_sounds import post_sounds_to_slack

    if not _db.is_active():
        return jsonify({"error": "Database not configured"}), 500

    channel = os.environ.get("SLACK_SOUNDS_CHANNEL", "")
    if not channel:
        return jsonify({"error": "SLACK_SOUNDS_CHANNEL not configured"}), 500

    result = post_sounds_to_slack(channel)
    return jsonify(result)


@webhooks_bp.post("/notion")
def notion_webhook():
    """Accept a campaign payload from Notion (via n8n, Make.com, or manual trigger).

    This endpoint receives pre-extracted campaign data and creates a new campaign.
    The caller is responsible for extracting fields from Notion's API format.
    """
    denial = _notion_webhook_denied()
    if denial is not None:
        return denial

    data = request.get_json()
    if not data:
        return jsonify({"error": "JSON body required"}), 400

    artist = (data.get("artist") or "").strip()
    song = (data.get("song") or "").strip()

    # Build title and slug
    title = data.get("title", "")
    if not title:
        if artist and song:
            title = f"{artist} - {song}"
        elif artist:
            title = artist
        elif song:
            title = song
        else:
            return jsonify({"error": "At least artist or song is required"}), 400

    slug = data.get("slug") or slugify(title)

    if _db.is_active():
        if _db.campaign_exists(slug):
            return jsonify({"error": f"Campaign '{slug}' already exists", "slug": slug}), 409
    else:
        return jsonify({"error": "Database not configured"}), 500

    # Extract sound ID from TikTok sound link if provided
    tiktok_sound = (data.get("tiktok_sound_link") or "").strip()
    sound_id = data.get("sound_id", "")
    if tiktok_sound and not sound_id:
        sound_id = extract_sound_id(tiktok_sound)

    meta = {
        "title": title,
        "name": title,
        "slug": slug,
        "artist": artist,
        "song": song,
        "official_sound": tiktok_sound,
        "sound_id": sound_id,
        "start_date": data.get("start_date", ""),
        "budget": float(data.get("budget", 0) or 0),
        "status": "queued",
        "platform": "tiktok",
        "created_at": datetime.now().isoformat(),
        "stats": {"total_views": 0, "total_likes": 0},
        # Extended fields from Notion CRM
        "source": "notion",
        "notion_page_id": data.get("notion_page_id", ""),
        "insta_sound": (data.get("insta_sound_link") or "").strip(),
        "cobrand_share_url": (data.get("cobrand_link") or "").strip(),
        "campaign_stage": data.get("campaign_stage", ""),
        "round": data.get("round", ""),
        "label": data.get("label", ""),
        "project_lead": data.get("project_lead", []),
        "client_email": data.get("client_email", ""),
        "content_types": data.get("content_types", []),
        "internal_captions": data["internal_captions"]
            if isinstance(data.get("internal_captions"), str) else None,
        "platform_split": data.get("platform_split", {}),
    }

    sound_url = _db._canonical_sound_url(tiktok_sound)
    result = _db.save_campaign(
        slug, meta, expected_official_sound="" if sound_url is not None else None,
        create_only=True,
    )
    if result not in (None, "updated"):
        if result == "exists":
            return jsonify({"error": f"Campaign '{slug}' already exists", "slug": slug}), 409
        if result == "linked":
            return jsonify({"error": "That CRM row already belongs to another campaign", "slug": slug,
                            "code": "linked"}), 409
        if result == "duplicate":
            return jsonify({"error": "That link already belongs to another campaign", "slug": slug,
                            "code": "duplicate"}), 409
        if result in ("conflict", "missing_revision"):
            return jsonify({"error": "Campaign changed while it was being created; retry the sync", "slug": slug,
                            "code": "conflict"}), 409
        return jsonify({"error": "Campaign could not be saved", "slug": slug,
                        "code": "save_failed"}), 500

    return jsonify({
        "ok": True,
        "slug": slug,
        "title": title,
        "message": f"Campaign '{title}' created from Notion",
    }), 201


@webhooks_bp.post("/notion/sync")
def notion_sync():
    """Manual trigger: run the shared CRM sync over the whole linked roster."""
    if not _db.is_active():
        return jsonify({"error": "Database not configured"}), 500
    return jsonify(sync_crm_campaigns())


def sync_crm_campaigns(scheduled: bool = False) -> dict:
    """Poll Notion CRM for new Client entries, create campaigns, refresh linked pages.

    Queries the Notion CRM database for entries with Pipeline Status = "Client"
    that haven't been synced yet, and creates campaigns for each one. Request
    independent; the caller checks that storage is active. ``scheduled`` bounds
    the linked-page follow-up (see ``_CRM_FOLLOWUP_*``); new-client discovery
    always runs in full.
    """
    from campaign_manager.services.notion import query_new_clients

    # Fetch ALL client rows, not just unsynced ones: the sync is add-only by
    # design, but content_types was empty for every campaign imported before
    # the property-name fix (0 of 326 populated while 286 of 300 CRM rows
    # carry tags). Existing campaigns are REFRESHED (content_types only —
    # operator-edited Hub fields are never touched), new ones are created.
    new_entries = query_new_clients(set())

    created = []
    skipped = []
    errors = []
    refreshed = []

    for entry in new_entries:
        slug = entry["slug"]

        if _db.campaign_exists(slug):
            # Niches and captions follow only the CRM row this campaign is
            # linked to, and only when readable; a same-titled row never
            # overwrites them.
            existing = _db.get_campaign(slug) or {}
            changes = {}
            if existing.get("notion_page_id") == entry["notion_page_id"]:
                entry_types = entry.get("content_types")
                if (entry_types is not None
                        and sorted(entry_types) != sorted(existing.get("content_types") or [])):
                    changes["content_types"] = entry_types
                entry_captions = entry.get("internal_captions")
                if entry_captions is not None and entry_captions != existing.get("internal_captions"):
                    changes["internal_captions"] = entry_captions
            if changes:
                _db.update_campaign_fields(slug, changes)
                refreshed.append({"slug": slug, **changes})
            else:
                skipped.append({"slug": slug, "reason": "already exists"})
            continue

        meta = {
            "title": entry["title"],
            "name": entry["title"],
            "slug": slug,
            "artist": entry["artist"],
            "song": entry["song"],
            "official_sound": entry["official_sound"],
            "sound_id": entry["sound_id"],
            "start_date": entry["start_date"],
            "budget": entry["budget"],
            "status": "queued",
            "platform": "tiktok",
            "created_at": datetime.now().isoformat(),
            "stats": {"total_views": 0, "total_likes": 0},
            # Extended fields
            "source": "notion",
            "notion_page_id": entry["notion_page_id"],
            "insta_sound": entry.get("insta_sound", ""),
            "cobrand_share_url": entry.get("cobrand_share_url", ""),
            "campaign_stage": entry.get("campaign_stage", ""),
            "round": entry.get("round", ""),
            "label": entry.get("label", ""),
            "project_lead": entry.get("project_lead", []),
            "client_email": entry.get("client_email", ""),
            "content_types": entry.get("content_types") or [],
            "internal_captions": entry.get("internal_captions"),
            "platform_split": entry.get("platform_split", {}),
        }

        sound_url = _db._canonical_sound_url(meta["official_sound"])
        result = _db.save_campaign(
            slug, meta, expected_official_sound="" if sound_url is not None else None,
            create_only=True,
        )
        if result not in (None, "updated"):
            if result == "exists":
                skipped.append({"slug": slug, "reason": "already exists"})
            elif result == "linked":
                skipped.append({"slug": slug, "reason": "CRM row already linked"})
            elif result == "duplicate":
                skipped.append({"slug": slug, "reason": "duplicate sound URL"})
            elif result in ("conflict", "missing_revision"):
                skipped.append({"slug": slug, "reason": "campaign changed during creation"})
            else:
                errors.append({"slug": slug, "reason": "campaign save failed"})
            continue
        created.append({"slug": slug, "title": entry["title"]})

    # Refresh pass for the EXISTING fleet, keyed by stored notion_page_id —
    # independent of Pipeline Status. The client-import funnel above only
    # sees 'Client' rows, but 782 of 783 CRM rows are 'Lead', and a
    # campaign's niche targets must keep syncing wherever the row lives.
    # A page we cannot read is skipped (never emptied); only actual changes
    # are written.
    from campaign_manager.services.notion import fetch_page_campaign_fields

    global _crm_followup_cursor
    links = _db.get_campaign_notion_links()
    attempted = 0
    pass_started = _crm_clock()
    if scheduled:
        links = sorted(links, key=lambda item: item["slug"])
        after = [item for item in links if item["slug"] > _crm_followup_cursor]
        links = after + links[:len(links) - len(after)]
    for link in links:
        if scheduled and (attempted >= _CRM_FOLLOWUP_BATCH
                          or _crm_clock() - pass_started >= _CRM_FOLLOWUP_BUDGET_SECONDS):
            break
        try:
            fields = fetch_page_campaign_fields(link["notion_page_id"])
        finally:
            attempted += 1
            if scheduled:
                _crm_followup_cursor = link["slug"]
        if fields is None:
            continue
        changes = {}
        fresh = fields["content_types"]
        if fresh is not None and sorted(fresh) != sorted(link["content_types"]):
            changes["content_types"] = fresh
        captions = fields["internal_captions"]
        if captions is not None and captions != link["internal_captions"]:
            changes["internal_captions"] = captions
        if changes:
            _db.update_campaign_fields(link["slug"], changes)
            refreshed.append({"slug": link["slug"], **changes})

    return {
        "ok": not errors,
        "created": created,
        "skipped": skipped,
        "errors": errors,
        "refreshed": refreshed,
        "message": f"Synced {len(created)} new campaign(s) from Notion"
            + (f", {len(refreshed)} refreshed" if refreshed else "")
            + (f", {len(skipped)} skipped" if skipped else ""),
    }
