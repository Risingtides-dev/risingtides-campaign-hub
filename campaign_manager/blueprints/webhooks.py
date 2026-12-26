"""Webhook endpoints for external integrations."""
import hmac
import os
import re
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


# ── Shared campaign intake ─────────────────────────────────────────────
#
# Both the webhook (/notion) and the sync (/notion/sync) endpoints funnel
# through the one function below so repeat bookings behave identically on
# every path. A repeat booking is keyed by notion_page_id, not by the title
# slug: a second CRM page whose title slugs to an existing campaign becomes a
# new round-suffixed campaign instead of being skipped or 409'd.

def _round_number(round_value) -> int | None:
    """Round N from a CRM round value like 'Round 2' (None when unset)."""
    match = re.search(r"\d+", str(round_value or ""))
    return int(match.group()) if match else None


def _is_round_of(slug: str, base_slug: str) -> bool:
    """True when ``slug`` is ``base_slug`` itself or one of its round siblings."""
    return _db.is_round_of(slug, base_slug)


def _existing_round_siblings(base_slug: str) -> int:
    """Campaigns that are this title's rounds: base or its round slugs."""
    return sum(1 for slug in _db.get_campaign_slugs() if _is_round_of(slug, base_slug))


def _resolve_round_slug(base_slug: str, round_value) -> str:
    """Round-suffixed slug for a repeat booking, never colliding.

    An explicit CRM round ('Round 2') picks its number; otherwise the next
    free number after the existing rounds (existing count + 1). If that
    suffix is already taken, keep incrementing so intake never 409s. The
    base is trimmed so the slug fits the 255-character column.
    """
    number = _round_number(round_value)
    if not number or number < 2:
        number = _existing_round_siblings(base_slug) + 1
    while _db.campaign_exists(_db.round_slug(base_slug, number)):
        number += 1
    return _db.round_slug(base_slug, number)


# A competing booking can claim the chosen slug between allocation and the
# locked insert; retry allocation a bounded number of times.
_SLUG_ALLOCATION_ATTEMPTS = 5


def _build_campaign_meta(slug: str, entry: dict) -> dict:
    """Campaign meta dict for save_campaign, from a normalized intake entry."""
    return {
        "title": entry["title"],
        "name": entry["title"],
        "slug": slug,
        "artist": entry.get("artist", ""),
        "song": entry.get("song", ""),
        "official_sound": entry.get("official_sound", ""),
        "sound_id": entry.get("sound_id", ""),
        "start_date": entry.get("start_date", ""),
        "budget": float(entry.get("budget", 0) or 0),
        "status": "queued",
        "platform": "tiktok",
        "created_at": datetime.now().isoformat(),
        "stats": {"total_views": 0, "total_likes": 0},
        "source": "notion",
        "notion_page_id": entry.get("notion_page_id", ""),
        "insta_sound": entry.get("insta_sound", ""),
        "cobrand_share_url": entry.get("cobrand_share_url", ""),
        "campaign_stage": entry.get("campaign_stage", ""),
        "round": entry.get("round", ""),
        "label": entry.get("label", ""),
        "project_lead": entry.get("project_lead", []),
        "client_email": entry.get("client_email", ""),
        "content_types": entry.get("content_types", []),
        "internal_captions": entry.get("internal_captions"),
        "platform_split": entry.get("platform_split", {}),
    }


def _intake_campaign(entry: dict) -> dict:
    """Create (or idempotently skip) one campaign from a normalized entry.

    Returns a result dict with ``status`` in:
      created | existing | conflict | skipped | error

    ``entry`` uses the same keys as ``services.notion.query_new_clients``
    rows: notion_page_id, title, slug, artist, song, official_sound,
    sound_id, start_date, budget, round, and the extended CRM fields.
    """
    page_id = _db.normalize_notion_page_id(entry.get("notion_page_id"))
    base_slug = (entry.get("slug") or "").strip() or slugify(entry.get("title") or "")

    slug = base_slug
    for _attempt in range(_SLUG_ALLOCATION_ATTEMPTS):
        # Idempotency: the same CRM page is one campaign no matter how often
        # it arrives (re-sync, or a webhook racing the sync). Never overwrite
        # the existing row — operator-edited Hub fields stay untouched.
        if page_id:
            existing = _db.get_campaign_by_notion_page_id(page_id)
            if existing:
                if _is_round_of(existing["slug"], base_slug):
                    return {"status": "existing", "slug": existing["slug"]}
                # The page belongs to a campaign under another title: never
                # create a second campaign for it.
                return {"status": "skipped", "slug": base_slug, "reason": "CRM row already linked"}

        slug = base_slug
        took_round_path = False
        if _db.campaign_exists(slug):
            # Without a CRM page id we cannot tell a repeat booking from a
            # plain duplicate, so keep the old slug-uniqueness refusal.
            if not page_id:
                return {"status": "conflict", "slug": slug}
            # A legacy row with no recorded page id may be this very CRM page,
            # so it only gets a sibling when the entry names a strictly later
            # round than the legacy row's own. Otherwise keep the refusal.
            legacy = _db.get_campaign(slug) or {}
            if not _db._notion_page_id_key(legacy.get("notion_page_id")):
                number = _round_number(entry.get("round"))
                if not number or number < 2 or number <= (_round_number(legacy.get("round")) or 1):
                    return {"status": "conflict", "slug": slug}
            # A different CRM page with the same title is a repeat booking.
            slug = _resolve_round_slug(slug, entry.get("round"))
            took_round_path = True

        meta = _build_campaign_meta(slug, entry)
        # Store the same normalized CRM page id the lookup used.
        meta["notion_page_id"] = page_id
        sound_url = _db._canonical_sound_url(meta["official_sound"])
        result = _db.save_campaign(
            slug, meta,
            expected_official_sound="" if sound_url is not None else None,
            create_only=True,
            # A reused sound is allowed ONLY on the round-suffixed path, and
            # only from a campaign in this title's round family with the same
            # artist+song. Any other reuse is refused as 'duplicate sound URL'.
            round_family=base_slug if took_round_path else None,
        )
        if result == "exists":
            # A competing insert claimed this slug first: recheck page
            # ownership and allocate again.
            continue
        if result not in (None, "updated"):
            if result == "linked":
                # A competing intake linked this page after our lookup: if
                # it is this title's round, the booking already exists.
                owner = _db.get_campaign_by_notion_page_id(page_id)
                if owner and _is_round_of(owner["slug"], base_slug):
                    return {"status": "existing", "slug": owner["slug"]}
                return {"status": "skipped", "slug": slug, "reason": "CRM row already linked"}
            if result == "duplicate":
                return {"status": "skipped", "slug": slug, "reason": "duplicate sound URL"}
            if result in ("conflict", "missing_revision"):
                return {"status": "skipped", "slug": slug, "reason": "campaign changed during creation"}
            return {"status": "error", "slug": slug, "reason": "campaign save failed"}
        # A new campaign already has an empty roster; never replace it here,
        # since a booking added after the insert committed would be deleted.
        return {"status": "created", "slug": slug}
    return {"status": "conflict", "slug": slug}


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

    # Build title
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

    if not _db.is_active():
        return jsonify({"error": "Database not configured"}), 500

    # Extract sound ID from TikTok sound link if provided
    tiktok_sound = (data.get("tiktok_sound_link") or "").strip()
    sound_id = data.get("sound_id", "")
    if tiktok_sound and not sound_id:
        sound_id = extract_sound_id(tiktok_sound)

    entry = {
        "notion_page_id": data.get("notion_page_id", ""),
        "title": title,
        "slug": data.get("slug") or slugify(title),
        "artist": artist,
        "song": song,
        "official_sound": tiktok_sound,
        "sound_id": sound_id,
        "start_date": data.get("start_date", ""),
        "budget": float(data.get("budget", 0) or 0),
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

    result = _intake_campaign(entry)
    slug = result["slug"]

    if result["status"] == "created":
        return jsonify({
            "ok": True,
            "slug": slug,
            "title": title,
            "message": f"Campaign '{title}' created from Notion",
        }), 201
    if result["status"] == "existing":
        return jsonify({
            "ok": True,
            "slug": slug,
            "title": title,
            "message": f"Campaign '{title}' already synced from Notion",
        }), 200
    if result["status"] == "conflict":
        return jsonify({"error": f"Campaign '{slug}' already exists", "slug": slug}), 409
    if result["status"] == "skipped":
        if result.get("reason") == "duplicate sound URL":
            return jsonify({"error": "That link already belongs to another campaign", "slug": slug,
                            "code": "duplicate"}), 409
        if result.get("reason") == "CRM row already linked":
            return jsonify({"error": "That CRM row already belongs to another campaign", "slug": slug,
                            "code": "linked"}), 409
        return jsonify({"error": "Campaign changed while it was being created; retry the sync", "slug": slug,
                        "code": "conflict"}), 409
    return jsonify({"error": "Campaign could not be saved", "slug": slug,
                    "code": "save_failed"}), 500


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
    unreadable = getattr(new_entries, "failed", False)

    created = []
    skipped = []
    errors = []
    refreshed = []

    for entry in new_entries:
        page_id = _db.normalize_notion_page_id(entry.get("notion_page_id"))
        base_slug = entry["slug"]

        # Refresh (not create) when this CRM page was already imported, or when
        # the title slug maps to a legacy campaign with no recorded page id
        # (the content_types backfill). The legacy match is page-id aware on
        # both sides: it only merges when the incoming entry ALSO has no page
        # id (an indistinguishable plain duplicate). A repeat booking — an
        # incoming page id, even where the existing campaign has none — falls
        # through to the shared intake below and becomes a round-suffixed
        # campaign instead of being silently merged.
        refresh_slug = None
        if page_id:
            existing_by_page = _db.get_campaign_by_notion_page_id(page_id)
            # A page linked under another title goes to intake, which reports
            # it as already linked rather than refreshing a renamed campaign.
            if existing_by_page and _is_round_of(existing_by_page["slug"], base_slug):
                refresh_slug = existing_by_page["slug"]
        if refresh_slug is None:
            existing = _db.get_campaign(base_slug)
            if existing is not None and not page_id and not (existing.get("notion_page_id") or ""):
                refresh_slug = base_slug

        if refresh_slug is not None:
            # Niches and captions follow only the CRM row this campaign is
            # linked to, and only when readable; a same-titled row never
            # overwrites them.
            existing = _db.get_campaign(refresh_slug) or {}
            changes = {}
            if _db._notion_page_id_key(existing.get("notion_page_id")) == _db._notion_page_id_key(page_id):
                entry_types = entry.get("content_types")
                if (entry_types is not None
                        and sorted(entry_types) != sorted(existing.get("content_types") or [])):
                    changes["content_types"] = entry_types
                entry_captions = entry.get("internal_captions")
                if entry_captions is not None and entry_captions != existing.get("internal_captions"):
                    changes["internal_captions"] = entry_captions
            if changes:
                _db.update_campaign_fields(refresh_slug, changes)
                refreshed.append({"slug": refresh_slug, **changes})
            else:
                skipped.append({"slug": refresh_slug, "reason": "already exists"})
            continue

        result = _intake_campaign(entry)
        status = result["status"]
        if status == "created":
            created.append({"slug": result["slug"], "title": entry["title"]})
        elif status in ("existing", "conflict"):
            skipped.append({"slug": result["slug"], "reason": "already exists"})
        elif status == "skipped":
            skipped.append({"slug": result["slug"],
                            "reason": result.get("reason") or "campaign changed during creation"})
        else:
            errors.append({"slug": result["slug"], "reason": "campaign save failed"})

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
            errors.append({"slug": link["slug"], "reason": "CRM page could not be read"})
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
        "ok": not errors and not unreadable,
        "crm_unreadable": unreadable,
        "created": created,
        "skipped": skipped,
        "errors": errors,
        "refreshed": refreshed,
        "message": f"Synced {len(created)} new campaign(s) from Notion"
            + (f", {len(refreshed)} refreshed" if refreshed else "")
            + (f", {len(skipped)} skipped" if skipped else ""),
    }
