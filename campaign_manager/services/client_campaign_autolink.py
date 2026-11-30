"""Give a partner tracking access to their new campaigns without staff action.

Hub campaigns carry no client. The Notion CRM does: a partner's entries share a
contact email domain, a label/partner name, or a billing note. This job reads
recent CRM entries, keeps the ones a configured rule attributes to a client,
and links the Hub campaigns that are the same release. It only ever adds links.

Rules come from ``CLIENT_CAMPAIGN_AUTOLINK``, a JSON object keyed by client ID::

    {"wve": {"email_domains": ["wve.la", "wvemedia.com"],
             "partner_contains": ["wve media"],
             "notes_contains": ["bill to: wve media"]}}
"""
import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import requests
from sqlalchemy.exc import IntegrityError

from campaign_manager import db
from campaign_manager.models import Campaign, ClientCampaignSubmission

logger = logging.getLogger(__name__)

CRM_LOOKBACK_DAYS = 120
# A Hub campaign is the CRM entry's release when it starts near the entry.
DAYS_BEFORE_ENTRY = 14
DAYS_AFTER_ENTRY = 45
NO_SONG_YET = {"", "na", "none", "tbd", "tba", "donothaveyet", "unknown"}

_in_progress = False
_lock = threading.Lock()


def get_interval_minutes():
    try:
        minutes = int(os.environ.get("CLIENT_CAMPAIGN_AUTOLINK_INTERVAL_MINUTES", "30"))
    except ValueError:
        minutes = 30
    return max(5, min(minutes, 1440))


def load_rules():
    """Parse the configured rules, dropping anything that could match everything."""
    raw = os.environ.get("CLIENT_CAMPAIGN_AUTOLINK", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        logger.warning("CLIENT_CAMPAIGN_AUTOLINK is not valid JSON; auto-link is off")
        return {}
    rules = {}
    for client_id, rule in (parsed.items() if isinstance(parsed, dict) else []):
        if not isinstance(rule, dict) or not 1 <= len(str(client_id).strip()) <= 100:
            continue
        clean = {
            key: [str(v).strip().lower() for v in rule.get(key, []) if len(str(v).strip()) >= 3]
            for key in ("email_domains", "partner_contains", "notes_contains")
            if isinstance(rule.get(key, []), list)
        }
        if any(clean.values()):
            rules[str(client_id).strip()] = clean
    return rules


def _plain(prop):
    """Plain text of a Notion property of any text-like type."""
    kind = (prop or {}).get("type")
    value = (prop or {}).get(kind)
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("name") or value.get("start") or ""
    if isinstance(value, list):
        return " ".join(
            part.get("plain_text") or part.get("name") or "" for part in value if isinstance(part, dict)
        )
    return ""


def fetch_crm_entries():
    """Recent CRM entries, or None when the CRM could not be read."""
    from campaign_manager.services import notion

    if not notion._get_api_key():
        return None
    source_id = notion.resolve_data_source_id(
        notion._get_database_id(), env_override="NOTION_CRM_DATA_SOURCE_ID"
    )
    if not source_id:
        return None
    since = (datetime.now(timezone.utc) - timedelta(days=CRM_LOOKBACK_DAYS)).date().isoformat()
    payload = {
        "filter": {"timestamp": "created_time", "created_time": {"on_or_after": since}},
        "page_size": 100,
    }
    entries = []
    for _ in range(20):
        try:
            response = requests.post(
                f"{notion.NOTION_API_BASE}/data_sources/{source_id}/query",
                headers=notion._headers(), json=payload, timeout=20,
            )
        except requests.RequestException as exc:
            logger.warning("Client auto-link could not reach the CRM: %s", exc)
            return None
        if response.status_code != 200:
            logger.warning("Client auto-link CRM query returned HTTP %s", response.status_code)
            return None
        body = response.json()
        for page in body.get("results", []):
            props = page.get("properties", {})
            entries.append({
                "page_id": page.get("id", ""),
                "artist": _plain(props.get("Artist Name")),
                "song": _plain(props.get("Song Name")),
                "email": _plain(props.get("Key Contact Email")),
                "partner": _plain(props.get("Label/Distro Partner")),
                "notes": _plain(props.get("Notes/ Thoughts to help the campaign")),
                "start": _plain(props.get("Desired Start Date")),
                "created": page.get("created_time", ""),
            })
        if not body.get("has_more"):
            return entries
        payload["start_cursor"] = body.get("next_cursor")
    return entries


def entry_client(entry, rules):
    """The one client a CRM entry belongs to, or None when unclear."""
    email_domain = entry["email"].strip().lower().rpartition("@")[2]
    partner = entry["partner"].lower()
    notes = entry["notes"].lower()
    owners = [
        client_id for client_id, rule in rules.items()
        if email_domain in rule.get("email_domains", [])
        or any(text in partner for text in rule.get("partner_contains", []))
        or any(text in notes for text in rule.get("notes_contains", []))
    ]
    return owners[0] if len(owners) == 1 else None


def _key(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _day(text):
    try:
        return date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


def same_release(entry, campaign):
    """Whether a Hub campaign is the release a CRM entry describes."""
    if campaign["notion_page_id"] and _key(campaign["notion_page_id"]) == _key(entry["page_id"]):
        return True
    artist = _key(entry["artist"])
    if not artist or artist != _key(campaign["artist"]):
        return False
    anchor = _day(entry["start"]) or _day(entry["created"])
    started = _day(campaign["start_date"]) or _day(campaign["created_at"])
    if not anchor or not started:
        return False
    if not -DAYS_BEFORE_ENTRY <= (started - anchor).days <= DAYS_AFTER_ENTRY:
        return False
    crm_song, hub_song = _key(entry["song"]), _key(campaign["song"])
    if crm_song in NO_SONG_YET or not hub_song:
        return True
    return hub_song in crm_song or crm_song in hub_song


def link_campaign(session, campaign_id, artist, song, sound_url, client_id, note):
    """Add an approved link row. The caller commits and handles a duplicate."""
    submission_id = str(uuid4())
    session.add(ClientCampaignSubmission(
        id=submission_id, client_id=client_id,
        idempotency_key=f"staff-link:{campaign_id}",
        brief={"artist": artist or "", "song": song or "", "sound_url": sound_url or "", "brief": note},
        status="approved", campaign_id=campaign_id,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))
    return submission_id


def autolink_client_campaigns(dry_run=False):
    """Link every unlinked Hub campaign that a rule attributes to a client."""
    rules = load_rules()
    summary = {"status": "ok", "linked": [], "dry_run": bool(dry_run)}
    if not rules:
        return {**summary, "status": "no_rules"}
    if not db.is_active():
        return {**summary, "status": "database_unavailable"}
    entries = fetch_crm_entries()
    if entries is None:
        return {**summary, "status": "crm_unavailable"}
    owned = [(entry, entry_client(entry, rules)) for entry in entries]
    owned = [(entry, client_id) for entry, client_id in owned if client_id]
    summary["crm_entries"] = len(owned)
    if not owned:
        return summary

    with db.get_session() as session:
        taken = {
            row[0] for row in session.query(ClientCampaignSubmission.campaign_id)
            .filter(ClientCampaignSubmission.campaign_id.isnot(None))
        }
        campaigns = [
            {
                "id": c.id, "slug": c.slug, "artist": c.artist, "song": c.song,
                "sound_url": c.official_sound, "start_date": c.start_date,
                "created_at": c.created_at.isoformat() if c.created_at else "",
                "notion_page_id": c.notion_page_id,
            }
            for c in session.query(Campaign).all() if c.id not in taken
        ]

    for campaign in campaigns:
        clients = {client_id for entry, client_id in owned if same_release(entry, campaign)}
        if len(clients) != 1:
            continue
        client_id = clients.pop()
        if not dry_run:
            with db.get_session() as session:
                link_campaign(
                    session, campaign["id"], campaign["artist"], campaign["song"],
                    campaign["sound_url"], client_id, "Linked automatically from the CRM.",
                )
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    continue
            logger.info("Client auto-link: %s now tracks %s", client_id, campaign["slug"])
        summary["linked"].append({"client_id": client_id, "campaign": campaign["slug"]})
    return summary


def run_autolink_job():
    """Scheduler entry point. Overlapping ticks are a no-op and nothing raises."""
    global _in_progress
    with _lock:
        if _in_progress:
            return
        _in_progress = True
    try:
        summary = autolink_client_campaigns()
        if summary["status"] != "ok" or summary["linked"]:
            logger.info("Client auto-link: %s", summary)
    except Exception:
        logger.exception("Client auto-link failed")
    finally:
        with _lock:
            _in_progress = False
