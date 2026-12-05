"""Campaign intake and field refresh from the Notion CRM."""
import logging
import os
import time
from datetime import datetime

from sqlalchemy.exc import IntegrityError

from campaign_manager import db
from campaign_manager.services import notion

log = logging.getLogger(__name__)

# Keep the per-page follow-up from consuming the next minute's import tick.
_REFRESH_WINDOW_SECONDS = 30
_REFRESH_BATCH_SIZE = 20
_refresh_after = ""


def sync_crm_campaigns(*, scheduled=False):
    """Import Client rows and refresh CRM-owned campaign fields."""
    global _refresh_after
    refresh_until = time.monotonic() + _REFRESH_WINDOW_SECONDS

    created = []
    skipped = []
    errors = []
    refreshed = []

    for entry in notion.query_new_clients(set()):
        slug = entry["slug"]

        if db.campaign_exists(slug):
            existing = db.get_campaign(slug) or {}
            entry_types = entry.get("content_types")
            existing_types = sorted(existing.get("content_types") or [])
            changes = {}
            linked_page = existing.get("notion_page_id")
            same_page = linked_page == entry["notion_page_id"]
            if (entry_types is not None and (same_page or not linked_page)
                    and sorted(entry_types) != existing_types):
                changes["content_types"] = entry_types
            # Captions follow the CRM row this campaign was imported from; a
            # same-titled row that is not its row never overwrites them.
            entry_captions = entry.get("internal_captions")
            if (entry_captions is not None and same_page
                    and entry_captions != existing.get("internal_captions")):
                changes["internal_captions"] = entry_captions
            if changes:
                db.update_campaign_fields(slug, changes)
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

        sound_url = db._canonical_sound_url(meta["official_sound"])
        try:
            result = db.save_campaign(
                slug, meta, expected_official_sound="" if sound_url is not None else None,
                create_only=True,
            )
        except IntegrityError:
            # A writer outside the import path can still race the insert.
            # Keep processing the other CRM rows after the database rolls it back.
            errors.append({"slug": slug, "reason": "campaign save failed"})
            continue
        if result not in (None, "updated"):
            if result == "duplicate":
                skipped.append({"slug": slug, "reason": "duplicate sound URL"})
            elif result in ("conflict", "missing_revision"):
                skipped.append({"slug": slug, "reason": "campaign changed during creation"})
            else:
                errors.append({"slug": slug, "reason": "campaign save failed"})
            continue
        created.append({"slug": slug, "title": entry["title"]})

    # Follow exact stored links regardless of Pipeline Status. The manual
    # endpoint walks the whole roster. Each tick picks up where it left off.
    links = db.get_campaign_notion_links()
    if scheduled:
        links.sort(key=lambda link: link["slug"])
        ahead = [link for link in links if link["slug"] > _refresh_after]
        behind = [link for link in links if link["slug"] <= _refresh_after]
        links = (ahead + behind)[:_REFRESH_BATCH_SIZE]
    for link in links:
        if scheduled:
            if time.monotonic() >= refresh_until:
                break
            _refresh_after = link["slug"]
        fields = notion.fetch_page_campaign_fields(link["notion_page_id"])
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
            db.update_campaign_fields(link["slug"], changes)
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


def run_notion_crm_sync():
    """Poll the CRM from the scheduler owner, without an HTTP request."""
    if not os.environ.get("NOTION_API_KEY", "").strip() or not db.is_active():
        return

    result = sync_crm_campaigns(scheduled=True)
    log.log(
        logging.INFO if result["ok"] else logging.WARNING,
        "Notion CRM sync: %d created, %d refreshed, %d skipped, %d save errors",
        len(result["created"]), len(result["refreshed"]), len(result["skipped"]),
        len(result["errors"]),
    )
