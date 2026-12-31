"""Email each campaign's client contact their TidesTracker link, exactly once.

Why a polling job and not a hook on "Create tracker": trackers are made both
from the Hub's button and by out-of-band tooling that writes
``tracker_campaign_id`` straight into the database. A job that looks for
"campaign has a tracker, has a client contact, hasn't been emailed" catches
every path.

A campaign has a tracker when ``tracker_campaign_id``/``tracker_url`` is set
on its row or a ``tracker_campaign_links`` row (Trackers page link) names its
slug, the same two sources ``db.get_tracker_ids_for_campaign`` reads.

Recipient: ``Campaign.client_email`` (Notion CRM "Key Contact Email", which the
intake forms fill from the submission's contact email).

Once-only guarantee:
  * ``tracker_email_sent_at`` is claimed with a conditional UPDATE
    (``... WHERE tracker_email_sent_at IS NULL``) *before* the send, so two
    overlapping runs can never both send.
  * A send that definitely failed (error response, or a connection that never
    opened) releases the claim and is retried on the next tick, up to
    ``TRACKER_EMAIL_MAX_ATTEMPTS``.
  * A send whose outcome is unknown (timeout, a dropped connection, or any unexpected error after the
    request may have gone out) keeps the claim: a missed email is better than
    a duplicate one.
  * Campaigns whose "Dashboard sent" box is already ticked are skipped; a
    successful send ticks it.

Backlog guard: only campaigns created at or after ``TRACKER_EMAIL_SINCE`` are
eligible, so turning this on never emails older campaigns.

Self-healing (each tick, before sending, for campaigns not yet emailed):
  * No ``client_email``: read "Key Contact Email" from the campaign's linked
    Notion CRM page; with no linked page, use the one CRM entry that is the
    same release. Tried again every tick until found.
  * No tracker after ``TRACKER_GRACE_MINUTES`` (the intake job normally makes
    it within seconds) and a Cobrand share link is set: make it, once
    (``tracker_autocreate_at`` claim, taken over after
    ``TRACKER_CLAIM_STALE_MINUTES`` if the process that held it died).
  * What is still missing is written to ``tracker_email_error`` as
    "waiting for: ...", which the Studio watchdog turns into one alert.
  * A send that definitely failed waits 10, 20, 40... minutes before the next
    try (``tracker_email_next_attempt_at``), up to ``TRACKER_EMAIL_MAX_ATTEMPTS``.
  * Every tick leaves one ``cron_log`` row (job_type ``tracker_email``) with
    its time and counts, so the watchdog can tell a stopped job from an idle one.

Second executor: ``python -m campaign_manager.services.tracker_client_email``
runs one pass outside the web app (the Studio watchdog uses it when the
hub's own job stops waking). The claims above make two executors safe.

Transport: Cloudflare Email Service REST API
(POST /accounts/{account_id}/email/sending/send). The ``from`` address must be
on a domain onboarded for Email Sending in that account.

Config (all env):
  TRACKER_EMAIL_ENABLED       "true" to schedule the job (default off)
  TRACKER_EMAIL_SINCE         ISO date/datetime; required, no default
  TRACKER_EMAIL_FROM          sender address, e.g. campaigns@<onboarded domain>
  TRACKER_EMAIL_FROM_NAME     display name (default "Rising Tides")
  TRACKER_EMAIL_REPLY_TO      optional reply-to address
  TRACKER_EMAIL_CONTACT_EMAIL optional address clients should write to with
                              questions (ignored, with a warning, if invalid);
                              replaces the "just reply" footer line
  TRACKER_EMAIL_CONTACT_NAME  optional first name shown before that address
  TRACKER_EMAIL_INTERVAL_MINUTES  default 10
  TRACKER_EMAIL_MAX_ATTEMPTS  default 5
  CLOUDFLARE_ACCOUNT_ID       account that owns the sending domain
  CLOUDFLARE_EMAIL_API_TOKEN  API token with "Email Sending: Edit"
"""
from __future__ import annotations

import html
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

import requests

from campaign_manager import db as _db
from campaign_manager.models import Campaign, CronLog, TrackerCampaignLink

log = logging.getLogger(__name__)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
HEARTBEAT_JOB_TYPE = "tracker_email"
TRACKER_GRACE_MINUTES = 30
# A claim is held for one request. An older one belongs to a process that died (a deploy) before it
# could release it. Trying again is safe: TidesTracker answers 409 with the tracker it already made.
TRACKER_CLAIM_STALE_MINUTES = 30
BACKOFF_BASE_MINUTES = 10
WAITING_PREFIX = "waiting for: "
HEAL_WINDOW_DAYS = 30  # a campaign nobody completes in a month stops being looked up


class SendFailed(Exception):
    """The provider definitely did not send. Safe to retry."""


class SendUncertain(Exception):
    """The request may have gone out. Never retry automatically."""


@dataclass(frozen=True)
class EmailConfig:
    since: datetime
    from_address: str
    from_name: str
    reply_to: str
    account_id: str
    api_token: str
    max_attempts: int
    contact_email: str = ""
    contact_name: str = ""


def is_enabled() -> bool:
    return os.environ.get("TRACKER_EMAIL_ENABLED", "").strip().lower() in ("1", "true", "yes")


def get_interval_minutes() -> int:
    try:
        return max(1, int(os.environ.get("TRACKER_EMAIL_INTERVAL_MINUTES", "10")))
    except ValueError:
        return 10


def load_config() -> Optional[EmailConfig]:
    """Return config, or None (with a log line) when anything required is missing."""
    since_raw = os.environ.get("TRACKER_EMAIL_SINCE", "").strip()
    from_address = os.environ.get("TRACKER_EMAIL_FROM", "").strip()
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.environ.get("CLOUDFLARE_EMAIL_API_TOKEN", "").strip()
    missing = [name for name, val in (
        ("TRACKER_EMAIL_SINCE", since_raw), ("TRACKER_EMAIL_FROM", from_address),
        ("CLOUDFLARE_ACCOUNT_ID", account_id), ("CLOUDFLARE_EMAIL_API_TOKEN", api_token),
    ) if not val]
    if missing:
        log.warning("tracker email: not configured, missing %s", ", ".join(missing))
        return None
    try:
        since = datetime.fromisoformat(since_raw)
    except ValueError:
        log.warning("tracker email: TRACKER_EMAIL_SINCE is not an ISO date: %r", since_raw)
        return None
    if since.tzinfo is not None:
        # Campaign.created_at is naive local time (datetime.now); compare like for like.
        since = since.astimezone().replace(tzinfo=None)
    try:
        max_attempts = max(1, int(os.environ.get("TRACKER_EMAIL_MAX_ATTEMPTS", "5")))
    except ValueError:
        max_attempts = 5
    contact_email = os.environ.get("TRACKER_EMAIL_CONTACT_EMAIL", "").strip()
    if contact_email and not _EMAIL_RE.match(contact_email):
        log.warning("tracker email: ignoring TRACKER_EMAIL_CONTACT_EMAIL, not a valid address")
        contact_email = ""
    return EmailConfig(
        since=since,
        from_address=from_address,
        from_name=os.environ.get("TRACKER_EMAIL_FROM_NAME", "Rising Tides").strip() or "Rising Tides",
        reply_to=os.environ.get("TRACKER_EMAIL_REPLY_TO", "").strip(),
        account_id=account_id,
        api_token=api_token,
        max_attempts=max_attempts,
        contact_email=contact_email,
        contact_name=os.environ.get("TRACKER_EMAIL_CONTACT_NAME", "").strip(),
    )


def tracker_link(campaign: Campaign, session=None) -> str:
    """The campaign's public tracker link: its own row first, then the first
    tracker linked to it from the Trackers page (``tracker_campaign_links``)."""
    from campaign_manager.services.tidestracker import canonicalize_tracker_url, tracker_url_for
    url = canonicalize_tracker_url(campaign.tracker_url or "")
    if not url and (campaign.tracker_campaign_id or "").strip():
        url = tracker_url_for(campaign.tracker_campaign_id.strip())
    if not url and session is not None and campaign.slug:
        row = (
            session.query(TrackerCampaignLink.tracker_id)
            .filter(TrackerCampaignLink.campaign_slug == campaign.slug)
            .filter(TrackerCampaignLink.tracker_id.isnot(None), TrackerCampaignLink.tracker_id != "")
            .order_by(TrackerCampaignLink.tracker_id)
            .first()
        )
        if row and (row[0] or "").strip():
            url = tracker_url_for(row[0].strip())
    return url


def _campaign_label(campaign: Campaign) -> str:
    song, artist = (campaign.song or "").strip(), (campaign.artist or "").strip()
    if song and artist:
        return f"{song} by {artist}"
    return song or artist or (campaign.title or "").strip() or "your campaign"


# Branded HTML body. Table layout with inline styles only: email clients drop
# <style> blocks, web fonts, SVG and external CSS. The bgcolor attributes are
# fallbacks for clients that ignore gradients. Placeholders are filled in one
# pass by ``_fill_template`` so substituted (untrusted) text is never rescanned.
TRACKER_EMAIL_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>Your live tracker for {{LABEL}}</title>
</head>
<body style="margin:0;padding:0;background-color:#060606;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#060606;">Your tracker is ready. Videos will show up as they post.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#060606" style="background-color:#060606;">
<tr><td align="center" style="padding:32px 16px;">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:560px;">
<tr><td style="padding:0 4px 20px 4px;font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:13px;line-height:20px;font-weight:700;letter-spacing:3px;color:#FAFCFF;">RISING TIDES</td></tr>
<tr><td bgcolor="#E100C3" style="height:4px;line-height:4px;font-size:0;background-color:#E100C3;background-image:linear-gradient(90deg,#E100C3 0%,#8500D7 100%);border-radius:12px 12px 0 0;">&nbsp;</td></tr>
<tr><td bgcolor="#141414" style="background-color:#141414;border-radius:0 0 12px 12px;padding:36px 32px 32px 32px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:12px;line-height:18px;font-weight:600;letter-spacing:2px;color:#E100C3;padding-bottom:12px;">YOUR TRACKER IS READY</td></tr>
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:26px;line-height:34px;font-weight:700;color:#FAFCFF;padding-bottom:16px;">{{LABEL}}</td></tr>
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:16px;line-height:26px;color:#B8B9BB;padding-bottom:28px;">Every video will show up on your tracker as it posts, with its views. It updates on its own, so you can check back any time.</td></tr>
<tr><td style="padding-bottom:28px;">
<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
<td align="center" bgcolor="#E100C3" style="background-color:#E100C3;background-image:linear-gradient(90deg,#E100C3 0%,#8500D7 100%);border-radius:999px;">
<a href="{{URL}}" target="_blank" style="display:inline-block;padding:14px 32px;font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:15px;line-height:20px;font-weight:600;color:#FFFFFF;text-decoration:none;border-radius:999px;">Open your tracker</a>
</td></tr></table>
</td></tr>
<tr><td style="border-top:1px solid #2A2A2A;padding-top:20px;font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:13px;line-height:20px;color:#909098;">Or paste this link into your browser:<br><a href="{{URL}}" target="_blank" style="color:#B8B9BB;text-decoration:underline;word-break:break-all;">{{URL}}</a></td></tr>
</table>
</td></tr>
<tr><td style="padding:20px 4px 0 4px;font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:12px;line-height:18px;color:#5A5C63;">{{FROM_NAME}}{{REPLY_LINE}}</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""

_PLACEHOLDER_RE = re.compile(r"\{\{(LABEL|URL|FROM_NAME|REPLY_LINE)\}\}")
_REPLY_TEXT = "Questions? Just reply to this email."
_CONTACT_LINK_STYLE = "color:#909098;text-decoration:underline;"


def _contact_text(cfg: EmailConfig) -> str:
    who = f"{cfg.contact_name} at " if cfg.contact_name else ""
    return f"This inbox isn't monitored. Questions? Email {who}{cfg.contact_email}"


def _contact_html(cfg: EmailConfig) -> str:
    who = f"{html.escape(cfg.contact_name)} at " if cfg.contact_name else ""
    shown = html.escape(cfg.contact_email)
    href = html.escape(cfg.contact_email, quote=True)
    return (
        f" &middot; This inbox isn't monitored. Questions? Email {who}"
        f'<a href="mailto:{href}" style="{_CONTACT_LINK_STYLE}">{shown}</a>'
    )


def _fill_template(template: str, values: dict) -> str:
    """Replace every placeholder in one pass; substituted text is not rescanned."""
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)


def build_message(campaign: Campaign, url: str, cfg: EmailConfig) -> dict:
    label = _campaign_label(campaign)
    subject = f"Your live tracker for {label}"
    text = (
        f"Your tracker is ready: {label}\n\n"
        "Every video will show up on your tracker as it posts, with its views. "
        "It updates on its own, so you can check back any time.\n\n"
        "Open your tracker:\n"
        f"{url}\n\n"
        f"{cfg.from_name}\n"
    )
    if cfg.contact_email:
        text += f"\n{_contact_text(cfg)}\n"
        reply_line = _contact_html(cfg)
    elif cfg.reply_to:
        text += f"\n{_REPLY_TEXT}\n"
        reply_line = f" &middot; {_REPLY_TEXT}"
    else:
        reply_line = ""
    body_html = _fill_template(TRACKER_EMAIL_HTML_TEMPLATE, {
        "LABEL": html.escape(label),
        "URL": html.escape(url, quote=True),
        "FROM_NAME": html.escape(cfg.from_name),
        "REPLY_LINE": reply_line,
    })
    msg = {
        "to": campaign.client_email.strip(),
        "from": {"address": cfg.from_address, "name": cfg.from_name},
        "subject": subject,
        "text": text,
        "html": body_html,
    }
    if cfg.reply_to:
        # The REST API spells this reply_to (the Workers binding uses replyTo).
        msg["reply_to"] = cfg.reply_to
    return msg


def cloudflare_send(message: dict, cfg: EmailConfig) -> dict:
    """POST one message. Raises SendFailed / SendUncertain; returns `result` on success."""
    url = f"{CLOUDFLARE_API_BASE}/accounts/{cfg.account_id}/email/sending/send"
    try:
        resp = requests.post(
            url, json=message, timeout=20,
            headers={"Authorization": f"Bearer {cfg.api_token}", "Content-Type": "application/json"},
        )
    except requests.ConnectTimeout as exc:
        raise SendFailed(f"connect timeout: {exc}") from exc
    except requests.Timeout as exc:
        raise SendUncertain(f"timeout waiting for Cloudflare: {exc}") from exc
    except requests.ConnectionError as exc:
        # Only a connection that never opened proves nothing was sent. A
        # dropped connection can come after Cloudflare took the whole POST.
        if _never_connected(exc):
            raise SendFailed(f"could not connect: {exc}") from exc
        raise SendUncertain(f"connection lost, outcome unknown: {exc}") from exc
    except requests.RequestException as exc:
        # e.g. a truncated response body after Cloudflare took the POST.
        raise SendUncertain(f"request error, outcome unknown: {exc}") from exc
    status = resp.status_code
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = None

    if body is not None and body.get("success") is True and status < 400:
        result = body.get("result")
        return result if isinstance(result, dict) else {}

    errors = (body or {}).get("errors") or []
    if not isinstance(errors, list):
        errors = [errors]
    detail = "; ".join(
        str(e.get("message") or e) if isinstance(e, dict) else str(e) for e in errors
    ) or (resp.text or "")[:300]
    # Only a clear rejection proves nothing went out: a 4xx (other than a
    # request timeout), or a readable body that says success is false. A 5xx,
    # a 408, or a reply we can't read may come after Cloudflare took the
    # message, so it keeps the claim and is never resent.
    rejected = (400 <= status < 500 and status != 408) or (
        status < 400 and body is not None and body.get("success") is False
    )
    if rejected:
        raise SendFailed(f"HTTP {status}: {detail}")
    raise SendUncertain(f"HTTP {status}, outcome unknown: {detail}")


def _never_connected(exc: requests.ConnectionError) -> bool:
    """True only when the error shows the TCP connection never opened (a TLS error never counts)."""
    if isinstance(exc, requests.exceptions.SSLError):
        # Requests raises SSLError both for a failed handshake and for a bad
        # TLS record while reading the reply, after the POST went out. It
        # can't tell them apart, so a TLS error never proves nothing was sent.
        return False
    from urllib3.exceptions import MaxRetryError, NameResolutionError, NewConnectionError
    seen, cur = set(), exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (NewConnectionError, NameResolutionError)):
            return True
        nxt = None
        if isinstance(cur, MaxRetryError):
            nxt = cur.reason
        elif cur.args and isinstance(cur.args[0], BaseException):
            nxt = cur.args[0]
        cur = nxt or cur.__cause__ or cur.__context__
    return False


def _eligible_ids(session, cfg: EmailConfig, at: datetime) -> list[int]:
    q = (
        session.query(Campaign.id)
        .filter(Campaign.tracker_email_sent_at.is_(None))
        .filter(Campaign.dashboard_sent_at.is_(None))
        .filter(Campaign.client_email.isnot(None), Campaign.client_email != "")
        .filter(
            ((Campaign.tracker_campaign_id.isnot(None)) & (Campaign.tracker_campaign_id != ""))
            | ((Campaign.tracker_url.isnot(None)) & (Campaign.tracker_url != ""))
            | Campaign.slug.in_(
                session.query(TrackerCampaignLink.campaign_slug)
                .filter(TrackerCampaignLink.tracker_id.isnot(None), TrackerCampaignLink.tracker_id != "")
            )
        )
        .filter(Campaign.created_at >= cfg.since)
        .filter(
            Campaign.tracker_email_next_attempt_at.is_(None)
            | (Campaign.tracker_email_next_attempt_at <= at)
        )
        .order_by(Campaign.id)
    )
    return [row[0] for row in q.all()]


def _pending_ids(session, cfg: EmailConfig, at: datetime) -> list[int]:
    """New campaigns (last 30 days) that have not had their email yet, whatever is missing."""
    q = (
        session.query(Campaign.id)
        .filter(Campaign.tracker_email_sent_at.is_(None))
        .filter(Campaign.dashboard_sent_at.is_(None))
        .filter(Campaign.created_at >= max(cfg.since, at - timedelta(days=HEAL_WINDOW_DAYS)))
        .order_by(Campaign.id)
    )
    return [row[0] for row in q.all()]


def first_address(raw) -> str:
    """The first valid address in a contact field ("a@x.com, b@y.com" -> a@x.com)."""
    if not isinstance(raw, str):
        return ""
    for part in re.split(r"[\s,;]+", raw.strip()):
        part = part.strip().strip("<>").strip()
        if _EMAIL_RE.match(part):
            return part
    return ""


def _crm_match_email(campaign: Campaign, entries: list) -> str:
    """The address of the one CRM entry that is this release, or "" if none or unclear."""
    from campaign_manager.services.client_campaign_autolink import same_release
    row = {
        "notion_page_id": campaign.notion_page_id or "",
        "artist": campaign.artist or "",
        "song": campaign.song or "",
        "start_date": campaign.start_date or "",
        "created_at": campaign.created_at.isoformat() if campaign.created_at else "",
    }
    found = {first_address(e.get("email")).lower() for e in entries if same_release(e, row)}
    found.discard("")
    return found.pop() if len(found) == 1 else ""


def _tracker_name(c: Campaign) -> str:
    # Same naming as the Hub's "Create tracker" button (campaigns.create_tracker).
    artist, song = c.artist or "", c.song or ""
    if artist and song:
        return f"{artist} - {song}"
    if artist:
        return f"{artist} Campaign"
    return c.title or c.slug


def _tracker_holder(tracker_id: str, slug: str) -> str:
    """Slug of another campaign that already uses this tracker ("" if none)."""
    with _db.get_session() as s:
        row = (
            s.query(Campaign.slug)
            .filter(Campaign.tracker_campaign_id == tracker_id, Campaign.slug != slug)
            .first()
        ) or (
            s.query(TrackerCampaignLink.campaign_slug)
            .filter(TrackerCampaignLink.tracker_id == tracker_id, TrackerCampaignLink.campaign_slug != slug)
            .first()
        )
    return row[0] if row else ""


def _create_tracker(c: Campaign) -> tuple:
    """Make the campaign's tracker. When TidesTracker says this Cobrand promotion already has one
    (the intake job made it but its id never reached the campaign), use that tracker, unless another
    campaign already uses it: then a person must say which campaign it belongs to."""
    from campaign_manager.services.tidestracker import (
        TidesTrackerError, create_tracker_campaign, tracker_url_for,
    )
    try:
        return create_tracker_campaign(
            name=_tracker_name(c), slug=c.slug, cobrand_share_url=c.cobrand_share_url,
        )
    except TidesTrackerError as exc:
        existing = (exc.existing_id or "").strip() if exc.status_code == 409 else ""
        if not existing:
            raise
        holder = _tracker_holder(existing, c.slug)
        if holder:
            raise TidesTrackerError(
                f"this Cobrand promotion is already tracked by tracker {existing}, which campaign "
                f"{holder} uses; a person must say which campaign it belongs to",
                status_code=409,
            ) from exc
        log.info("tracker email: %s already had tracker %s on TidesTracker; using it", c.slug, existing)
        return existing, tracker_url_for(existing)


def _claim_tracker_create(session, campaign_id: int, at: datetime) -> bool:
    updated = (
        session.query(Campaign)
        .filter(Campaign.id == campaign_id)
        .filter(Campaign.tracker_autocreate_at.is_(None)
                | (Campaign.tracker_autocreate_at < at - timedelta(minutes=TRACKER_CLAIM_STALE_MINUTES)))
        .filter(Campaign.tracker_campaign_id.is_(None) | (Campaign.tracker_campaign_id == ""))
        .update({Campaign.tracker_autocreate_at: at}, synchronize_session=False)
    )
    session.commit()
    return updated == 1


def heal_missing_pieces(
    cfg: EmailConfig,
    now: Optional[Callable[[], datetime]] = None,
    page_fields: Optional[Callable[[str], Optional[dict]]] = None,
    crm_entries: Optional[Callable[[], Optional[list]]] = None,
    make_tracker: Optional[Callable[[Campaign], tuple]] = None,
) -> dict:
    """Fill a new campaign's client email and tracker when they are missing.

    Runs every tick for every new campaign that has not had its email, so a
    contact added to Notion later, or a Cobrand link added later, is picked up
    without anyone pressing anything.
    """
    from campaign_manager.services import client_campaign_autolink, notion

    now = now or datetime.now
    page_fields = page_fields or notion.fetch_page_campaign_fields
    crm_entries = crm_entries or client_campaign_autolink.fetch_crm_entries
    make_tracker = make_tracker or _create_tracker
    summary = {"email_filled": 0, "tracker_created": 0, "waiting": 0}
    crm, crm_read = None, False  # read at most once per tick, and only when needed

    with _db.get_session() as s:
        ids = _pending_ids(s, cfg, now())

    for campaign_id in ids:
        missing = []
        with _db.get_session() as s:
            c = s.get(Campaign, campaign_id)
            if c is None:
                continue
            if not (c.client_email or "").strip():
                if (c.notion_page_id or "").strip():
                    fields = page_fields(c.notion_page_id.strip())
                    if fields is None:
                        email, why = "", "its Notion CRM page could not be read"
                    else:
                        email = first_address(fields.get("client_email"))
                        why = "Key Contact Email is empty on its Notion CRM page"
                else:
                    if not crm_read:
                        crm, crm_read = crm_entries(), True
                    email = _crm_match_email(c, crm or [])
                    why = ("no Notion CRM page is linked and the CRM could not be read" if crm is None
                           else "no Notion CRM page is linked and no single CRM entry matches it")
                if email:
                    c.client_email = email
                    summary["email_filled"] += 1
                    log.info("tracker email: filled client email for %s from the CRM", c.slug)
                else:
                    missing.append(f"client email ({why})")
            s.commit()

            has_tracker = bool(tracker_link(c, s))
            make = False
            if not has_tracker:
                age = now() - (c.created_at or now())
                if not (c.cobrand_share_url or "").strip():
                    missing.append("tracker (the campaign has no Cobrand share link)")
                elif age < timedelta(minutes=TRACKER_GRACE_MINUTES):
                    missing.append("tracker (giving the intake job time to make it)")
                elif _claim_tracker_create(s, campaign_id, now()):
                    make = True
                else:
                    missing.append("tracker (an earlier try to make it did not finish)")
            snapshot = Campaign(
                slug=c.slug, title=c.title, artist=c.artist, song=c.song,
                cobrand_share_url=c.cobrand_share_url,
            )

        if make:
            try:
                tracker_id, tracker_url = make_tracker(snapshot)
                _db.update_campaign_fields(snapshot.slug, {
                    "tracker_campaign_id": tracker_id, "tracker_url": tracker_url,
                })
                summary["tracker_created"] += 1
                log.info("tracker email: made the tracker for %s", snapshot.slug)
            except Exception as exc:  # TidesTrackerError, a bad reply, or a DB error
                # Release the claim so the next tick retries; a stuck claim would mean no email ever.
                with _db.get_session() as s:
                    s.query(Campaign).filter(Campaign.id == campaign_id).update(
                        {Campaign.tracker_autocreate_at: None}, synchronize_session=False)
                    s.commit()
                missing.append(f"tracker (making it failed: {str(exc)[:200]})")

        with _db.get_session() as s:
            c = s.get(Campaign, campaign_id)
            if c is None:
                continue
            current = c.tracker_email_error or ""
            if missing:
                note = WAITING_PREFIX + "; ".join(missing)
                if current != note and (not current or current.startswith(WAITING_PREFIX)):
                    c.tracker_email_error = note
                summary["waiting"] += 1
            elif current.startswith(WAITING_PREFIX):
                c.tracker_email_error = None
            s.commit()
    return summary


def _heartbeat(at: datetime, summary: dict) -> None:
    """One cron_log row per job, rewritten every tick: when it last woke and what it did."""
    try:
        with _db.get_session() as s:
            row = (s.query(CronLog).filter(CronLog.job_type == HEARTBEAT_JOB_TYPE)
                   .order_by(CronLog.id.desc()).first())
            if row is None:
                row = CronLog(job_type=HEARTBEAT_JOB_TYPE, status="completed", started_at=at)
                s.add(row)
            row.status = "completed"
            row.started_at = at
            row.finished_at = datetime.now()
            row.summary = summary
            s.commit()
    except Exception:  # never let the heartbeat stop a send; the watchdog sees a stale beat
        log.exception("tracker email: heartbeat write failed")


def _claim(session, campaign_id: int, now: datetime) -> bool:
    """Atomically take the once-only slot. True if this run owns the send."""
    updated = (
        session.query(Campaign)
        .filter(Campaign.id == campaign_id)
        .filter(Campaign.tracker_email_sent_at.is_(None))
        .filter(Campaign.dashboard_sent_at.is_(None))
        .update({Campaign.tracker_email_sent_at: now}, synchronize_session=False)
    )
    session.commit()
    return updated == 1


def run_tracker_email_pass(
    cfg: Optional[EmailConfig] = None,
    send: Optional[Callable[[dict, EmailConfig], dict]] = None,
    now: Optional[Callable[[], datetime]] = None,
    heal: Optional[Callable[..., dict]] = None,
) -> dict:
    """One scheduler tick. Returns counts for logging/tests.

    ``heal`` fills missing client emails and trackers first. The scheduler's
    call (no ``cfg``) always heals; a caller passing ``cfg`` heals only when it
    passes ``heal`` too.
    """
    summary = {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0}
    if not _db.is_active():
        return summary
    if cfg is None and not is_enabled():
        # The SQLAlchemy jobstore can keep this job after the flag is turned
        # off; the flag is re-checked on every tick so "off" means off.
        return summary
    if cfg is None and heal is None:
        heal = heal_missing_pieces
    cfg = cfg or load_config()
    if cfg is None:
        return summary
    send = send or cloudflare_send
    now = now or datetime.now
    started = now()

    healed = {}
    if heal is not None:
        try:
            healed = heal(cfg, now=now)
        except Exception:  # a CRM or tracker outage must not stop ready emails going out
            log.exception("tracker email: heal step failed; sending what is ready")
            healed = {"error": "heal step failed"}

    with _db.get_session() as s:
        ids = _eligible_ids(s, cfg, now())

    for campaign_id in ids:
        with _db.get_session() as s:
            c = s.get(Campaign, campaign_id)
            if c is None:
                continue
            attempts = c.tracker_email_attempts or 0
            address = (c.client_email or "").strip()
            url = tracker_link(c, s)
            if attempts >= cfg.max_attempts:
                summary["skipped"] += 1
                continue
            if not _EMAIL_RE.match(address) or not url:
                if c.tracker_email_error != "invalid recipient or tracker link":
                    c.tracker_email_error = "invalid recipient or tracker link"
                    s.commit()
                summary["skipped"] += 1
                continue
            message = build_message(c, url, cfg)
            slug = c.slug
            if not _claim(s, campaign_id, now()):
                summary["skipped"] += 1
                continue

        try:
            result = send(message, cfg)
        except SendFailed as exc:
            log.warning("tracker email: send failed for %s (attempt %d): %s", slug, attempts + 1, exc)
            # Back off 10, 20, 40... minutes so a provider outage is waited out, not hammered.
            wait = timedelta(minutes=BACKOFF_BASE_MINUTES * 2 ** attempts)
            error = str(exc)[:1000]
            if attempts + 1 >= cfg.max_attempts:
                error = f"gave up after {attempts + 1} tries: {error}"
            _record(campaign_id, attempts + 1, error, release=True, next_attempt_at=now() + wait)
            summary["failed"] += 1
            continue
        except Exception as exc:  # SendUncertain or anything unexpected: may have gone out
            log.error("tracker email: outcome unknown for %s, not retrying: %s", slug, exc)
            _record(campaign_id, attempts + 1, f"uncertain: {str(exc)[:1000]}", release=False)
            summary["uncertain"] += 1
            continue

        bounced = (result or {}).get("permanent_bounces") or []
        suppressed = (result or {}).get("suppressed_recipients") or []
        note = None
        if bounced or suppressed:
            note = f"bounced={bounced} suppressed={suppressed}"
            log.warning("tracker email: %s accepted but not delivered: %s", slug, note)
        _record(campaign_id, attempts + 1, note, release=False, mark_dashboard_sent=not note)
        log.info("tracker email: sent tracker link for %s", slug)
        summary["sent"] += 1

    if any(summary.values()) or any(v for k, v in healed.items() if k != "waiting"):
        log.info("tracker email pass: %s healed: %s", summary, healed)
    _heartbeat(started, {**summary, **{f"heal_{k}": v for k, v in healed.items()}})
    return summary


def _record(campaign_id: int, attempts: int, error: Optional[str], release: bool,
            mark_dashboard_sent: bool = False, next_attempt_at: Optional[datetime] = None) -> None:
    with _db.get_session() as s:
        c = s.get(Campaign, campaign_id)
        if c is None:
            return
        c.tracker_email_attempts = attempts
        c.tracker_email_error = error
        c.tracker_email_next_attempt_at = next_attempt_at
        if release:
            c.tracker_email_sent_at = None
        elif mark_dashboard_sent and c.dashboard_sent_at is None:
            c.dashboard_sent_at = c.tracker_email_sent_at or datetime.now()
        s.commit()


def main() -> int:
    """One pass outside the web app (the Studio watchdog's second executor).

    Uses the same env as the hub (``railway run``). Prints the counts as JSON.
    Exits 0 even when the flag is off, so the caller reads the printed state.
    """
    import json
    import time
    # The hub stores naive UTC times (Railway runs in UTC) and load_config turns
    # TRACKER_EMAIL_SINCE into local time. Off Railway, local time must be UTC too,
    # or campaigns from before switch-on qualify (12-17: a run in Eastern time did).
    os.environ["TZ"] = "UTC"
    time.tzset()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not _db.init(reconcile_schema=False):
        print(json.dumps({"error": "no DATABASE_URL"}))
        return 2
    if not is_enabled():
        print(json.dumps({"enabled": False}))
        return 0
    print(json.dumps({"enabled": True, **run_tracker_email_pass()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
