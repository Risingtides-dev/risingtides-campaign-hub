"""Single-client campaign intake and tracking."""
import json
import re
from datetime import datetime, timezone
from hmac import compare_digest
from urllib.parse import urlsplit
from uuid import uuid4

import click
from flask import Blueprint, current_app, jsonify, request, url_for
from sqlalchemy.exc import IntegrityError

from campaign_manager import db
from campaign_manager.models import Campaign, ClientCampaignSubmission
from campaign_manager.services.campaign_report import build_report
from campaign_manager.services.client_campaign_autolink import (
    autolink_client_campaigns, link_campaign,
)

client_campaigns_bp = Blueprint("client_campaigns", __name__)


@client_campaigns_bp.before_request
def authenticate():
    expected = current_app.config["CLIENT_CAMPAIGN_API_KEY"]
    client_id = current_app.config["CLIENT_CAMPAIGN_ID"]
    if not expected or not 1 <= len(client_id) <= 100:
        return jsonify(error="Client API unavailable"), 503
    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(supplied.encode(), expected.encode()):
        return jsonify(error="Invalid API key"), 401, {"WWW-Authenticate": "Bearer"}
    if not db.is_active():
        return jsonify(error="Client API unavailable"), 503


@client_campaigns_bp.after_request
def prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def submission_response(row):
    brief = row.brief or {}
    return {
        "id": row.id,
        "status": row.status,
        "artist": brief.get("artist") or None,
        "song": brief.get("song") or None,
        "submitted_at": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }


POST_PLATFORMS = {
    "www.tiktok.com": "tiktok", "tiktok.com": "tiktok",
    "www.instagram.com": "instagram", "instagram.com": "instagram",
}


def public_posts(posts):
    """Keep the explicit public field list and drop non-public or tracking URLs."""
    result = []
    for post in posts:
        try:
            url = urlsplit(post["url"])
        except ValueError:
            continue
        platform = POST_PLATFORMS.get(url.netloc.lower())
        if url.scheme == "https" and platform:
            result.append({
                "url": url._replace(query="", fragment="").geturl(),
                "platform": platform,
                "views": post["views"],
                "likes": post["likes"],
                "upload_date": post["upload_date"],
            })
    return result


def tracking_response(report, *, include_posts):
    if report is None:
        return None
    result = {
        "title": report["title"],
        "start_date": report["start_date"],
        "post_count": report["headline"]["post_count"],
        "total_views": report["headline"]["total_views"],
        "total_likes": report["headline"]["total_likes"],
        "source": report["source"] or None,
        "fetched_at": report["fetched_at"] or None,
        "stale_since": report["stale_since"] or None,
    }
    if include_posts:
        # The report sorts posts by views, so the highlights are the first ten.
        result["posts"] = public_posts(report["posts"])
        result["top_posts"] = result["posts"][:10]
    return result


@client_campaigns_bp.post("/api/v1/campaigns")
def submit():
    if current_app.config.get("CLIENT_CAMPAIGN_READ_ONLY"):
        return jsonify(error="Submissions are not enabled for this key"), 403
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
        return jsonify(error="A valid Idempotency-Key header is required"), 400

    if not request.is_json:
        return jsonify(error="Send an application/json body"), 415
    body = request.stream.read(16_385)
    if len(body) > 16_384:
        return jsonify(error="Submission exceeds 16 KiB"), 413
    try:
        payload = current_app.json.loads(body)
    except (ValueError, RecursionError):
        return jsonify(error="Invalid JSON"), 400
    limits = {"artist": 255, "song": 255, "sound_url": 2048, "brief": 4000}
    if not isinstance(payload, dict) or payload.keys() != limits.keys():
        return jsonify(error="Send artist, song, sound_url, and brief"), 400
    brief = {}
    for name, limit in limits.items():
        value = payload[name]
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            return jsonify(error=f"{name} must contain 1–{limit} characters"), 400
        value = value.strip()
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return jsonify(error=f"{name} must be valid UTF-8"), 400
        if "\x00" in value:
            return jsonify(error=f"{name} contains a null character"), 400
        brief[name] = value

    try:
        sound = urlsplit(brief["sound_url"])
    except ValueError:
        return jsonify(error="sound_url must be an HTTPS TikTok URL"), 400
    if sound.scheme != "https" or sound.netloc.lower() not in {
        "tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    } or not sound.path.strip("/"):
        return jsonify(error="sound_url must be an HTTPS TikTok URL"), 400

    client_id = current_app.config["CLIENT_CAMPAIGN_ID"]
    with db.get_session() as session:
        insert = db.dialect_insert(ClientCampaignSubmission).values(
            id=str(uuid4()), client_id=client_id, idempotency_key=key,
            brief=brief, created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ).on_conflict_do_nothing(index_elements=["client_id", "idempotency_key"])
        created = session.execute(insert).rowcount == 1
        row = session.query(ClientCampaignSubmission).filter_by(
            client_id=client_id, idempotency_key=key
        ).one()
        if row.brief != brief:
            return jsonify(error="Idempotency key already used for another submission"), 409
        result = submission_response(row)
        session.commit()
    return jsonify(result), 201 if created else 200, {
        "Location": url_for(".tracking", submission_id=result["id"])
    }


@client_campaigns_bp.get("/api/v1/campaigns/<uuid:submission_id>")
def tracking(submission_id):
    with db.get_session() as session:
        row = session.query(ClientCampaignSubmission).filter_by(
            id=str(submission_id), client_id=current_app.config["CLIENT_CAMPAIGN_ID"]
        ).one_or_none()
        if row is None:
            return jsonify(error="Campaign not found"), 404
        result = submission_response(row)
        # Keep the approved campaign identity stable while the report reads
        # through the Hub's slug-based reader.
        campaign = None
        if row.campaign_id:
            campaign = session.get(Campaign, row.campaign_id, with_for_update={"read": True})
        report = build_report(campaign.slug, summary_only=True) if campaign else None

    result["tracking"] = tracking_response(report, include_posts=True)
    return jsonify(result)


@client_campaigns_bp.get("/api/v1/campaigns")
def list_campaigns():
    """Every campaign this client owns, with headline numbers and no post lists."""
    with db.get_session() as session:
        rows = session.query(ClientCampaignSubmission).filter_by(
            client_id=current_app.config["CLIENT_CAMPAIGN_ID"]
        ).order_by(ClientCampaignSubmission.created_at, ClientCampaignSubmission.id).all()
        items = []
        for row in rows:
            campaign = session.get(Campaign, row.campaign_id) if row.campaign_id else None
            items.append((submission_response(row), campaign.slug if campaign else None))

    campaigns = []
    for item, slug in items:
        report = build_report(slug, summary_only=True) if slug else None
        item["tracking"] = tracking_response(report, include_posts=False)
        campaigns.append(item)
    return jsonify(campaigns=campaigns)


@click.group("client-campaigns")
def review_cli():
    """Review client campaign submissions."""


@review_cli.command("pending")
def pending():
    if not db.is_active():
        raise click.ClickException("Database is unavailable.")
    with db.get_session() as session:
        rows = session.query(ClientCampaignSubmission).filter_by(
            status="pending_review"
        ).order_by(ClientCampaignSubmission.created_at).all()
        click.echo(json.dumps([
            {**submission_response(row), "client_id": row.client_id, "brief": row.brief}
            for row in rows
        ], indent=2))


@review_cli.command("link")
@click.argument("campaign_slug")
@click.option("--client", "client_id", help="Client ID. Defaults to CLIENT_CAMPAIGN_ID.")
def link(campaign_slug, client_id):
    """Give a client tracking access to an existing Hub campaign."""
    if not db.is_active():
        raise click.ClickException("Database is unavailable.")
    client_id = (client_id or current_app.config["CLIENT_CAMPAIGN_ID"] or "").strip()
    if not 1 <= len(client_id) <= 100:
        raise click.UsageError("Pass --client or set CLIENT_CAMPAIGN_ID.")
    with db.get_session() as session:
        campaign = session.query(Campaign).filter_by(slug=campaign_slug).one_or_none()
        if campaign is None:
            raise click.ClickException("Hub campaign not found.")
        submission_id = link_campaign(
            session, campaign.id, campaign.artist, campaign.song, campaign.official_sound,
            client_id, "Linked by Rising Tides staff.",
        )
        try:
            session.commit()
        except IntegrityError as exc:
            raise click.ClickException("Hub campaign is already linked.") from exc
    click.echo(submission_id)


@review_cli.command("autolink")
@click.option("--dry-run", is_flag=True, help="Show what would be linked without linking.")
def autolink(dry_run):
    """Link new campaigns that the CRM attributes to a configured client."""
    click.echo(json.dumps(autolink_client_campaigns(dry_run=dry_run), indent=2))


@review_cli.command("review")
@click.argument("submission_id", type=click.UUID)
@click.option("--campaign", "campaign_slug", help="Link an existing Hub campaign by slug.")
@click.option("--reject", is_flag=True, help="Reject the submission.")
def review(submission_id, campaign_slug, reject):
    if not db.is_active():
        raise click.ClickException("Database is unavailable.")
    if bool(campaign_slug) == reject:
        raise click.UsageError("Choose either --campaign or --reject.")
    with db.get_session() as session:
        row = session.query(ClientCampaignSubmission).filter_by(
            id=str(submission_id)
        ).with_for_update().one_or_none()
        if row is None or row.status != "pending_review":
            raise click.ClickException("Pending submission not found.")
        if reject:
            row.status = "rejected"
        else:
            campaign = session.query(Campaign).filter_by(slug=campaign_slug).one_or_none()
            if campaign is None:
                raise click.ClickException("Hub campaign not found.")
            row.campaign_id = campaign.id
            row.status = "approved"
        status = row.status
        try:
            session.commit()
        except IntegrityError as exc:
            raise click.ClickException(
                "Hub campaign could not be linked. Check whether it is already linked."
            ) from exc
    click.echo(status)
