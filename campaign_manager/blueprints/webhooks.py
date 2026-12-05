"""Webhook endpoints for external integrations."""
import hmac
import os
from datetime import datetime

from flask import Blueprint, jsonify, request

from campaign_manager import db as _db
from campaign_manager.utils.helpers import slugify, extract_sound_id

webhooks_bp = Blueprint("webhooks", __name__, url_prefix="/api/webhooks")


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
    """Poll the Notion CRM for new campaigns and refresh CRM-owned fields."""
    if not _db.is_active():
        return jsonify({"error": "Database not configured"}), 500

    from campaign_manager.services.notion_crm_sync import sync_crm_campaigns

    return jsonify(sync_crm_campaigns())
