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
from datetime import datetime
from typing import Callable, Optional

import requests

from campaign_manager import db as _db
from campaign_manager.models import Campaign, TrackerCampaignLink

log = logging.getLogger(__name__)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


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
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#060606;">Your campaign is live. Follow the results as they come in.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#060606" style="background-color:#060606;">
<tr><td align="center" style="padding:32px 16px;">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:560px;">
<tr><td style="padding:0 4px 20px 4px;font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:13px;line-height:20px;font-weight:700;letter-spacing:3px;color:#FAFCFF;">RISING TIDES</td></tr>
<tr><td bgcolor="#E100C3" style="height:4px;line-height:4px;font-size:0;background-color:#E100C3;background-image:linear-gradient(90deg,#E100C3 0%,#8500D7 100%);border-radius:12px 12px 0 0;">&nbsp;</td></tr>
<tr><td bgcolor="#141414" style="background-color:#141414;border-radius:0 0 12px 12px;padding:36px 32px 32px 32px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:12px;line-height:18px;font-weight:600;letter-spacing:2px;color:#E100C3;padding-bottom:12px;">YOUR CAMPAIGN IS LIVE</td></tr>
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:26px;line-height:34px;font-weight:700;color:#FAFCFF;padding-bottom:16px;">{{LABEL}}</td></tr>
<tr><td style="font-family:Poppins,'Segoe UI',Helvetica,Arial,sans-serif;font-size:16px;line-height:26px;color:#B8B9BB;padding-bottom:28px;">Videos are going up now. Your tracker shows every post and its views in one place, and it updates on its own, so you can check back any time.</td></tr>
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
        f"Your campaign is live: {label}\n\n"
        "Videos are going up now. Your tracker shows every post and its views in one place, "
        "and it updates on its own, so you can check back any time.\n\n"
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


def _eligible_ids(session, cfg: EmailConfig) -> list[int]:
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
        .order_by(Campaign.id)
    )
    return [row[0] for row in q.all()]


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
) -> dict:
    """One scheduler tick. Returns counts for logging/tests."""
    summary = {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0}
    if not _db.is_active():
        return summary
    if cfg is None and not is_enabled():
        # The SQLAlchemy jobstore can keep this job after the flag is turned
        # off; the flag is re-checked on every tick so "off" means off.
        return summary
    cfg = cfg or load_config()
    if cfg is None:
        return summary
    send = send or cloudflare_send
    now = now or datetime.now

    with _db.get_session() as s:
        ids = _eligible_ids(s, cfg)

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
            _record(campaign_id, attempts + 1, str(exc)[:1000], release=True)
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

    if any(summary.values()):
        log.info("tracker email pass: %s", summary)
    return summary


def _record(campaign_id: int, attempts: int, error: Optional[str], release: bool,
            mark_dashboard_sent: bool = False) -> None:
    with _db.get_session() as s:
        c = s.get(Campaign, campaign_id)
        if c is None:
            return
        c.tracker_email_attempts = attempts
        c.tracker_email_error = error
        if release:
            c.tracker_email_sent_at = None
        elif mark_dashboard_sent and c.dashboard_sent_at is None:
            c.dashboard_sent_at = c.tracker_email_sent_at or datetime.now()
        s.commit()
