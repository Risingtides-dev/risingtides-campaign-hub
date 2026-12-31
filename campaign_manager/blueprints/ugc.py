"""Campaign Hub booking offers for the authenticated Creator Portal."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
import uuid
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from campaign_manager import db
from campaign_manager.models import Campaign, Creator, UGCOffer
from campaign_manager.utils.rate_limit import SlidingWindowLimiter, client_ip

ugc_bp = Blueprint("ugc", __name__)
_failed = SlidingWindowLimiter(10, 600)
LINK_LIFETIME = 7 * 86400


def _response(data, status=200):
    return jsonify(data), status, {"Cache-Control": "private, no-store"}


class Refused(Exception):
    def __init__(self, message, status=409):
        self.message, self.status = message, status


@ugc_bp.errorhandler(Refused)
def refused(exc):
    return _response({"error": exc.message}, exc.status)


@ugc_bp.errorhandler(SQLAlchemyError)
def database_error(exc):
    # Database exceptions can contain private query parameters.
    return _response({"error": "Booking unavailable"}, 503)


def _input(*, service=False):
    if service:
        key = (current_app.config.get("PORTAL_UGC_KEY") or "").strip()
        if len(key) < 32:
            raise Refused("Portal unavailable", 503)
        if not hmac.compare_digest(request.headers.get("X-Portal-Key", "").encode(), key.encode()):
            if not _failed.allow(client_ip()):
                raise Refused("Too many attempts", 429)
            raise Refused("Unauthorized", 401)
    if not db.is_active():
        raise Refused("Booking unavailable", 503)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Refused("Expected an object", 400)
    return data


def _string(value):
    return value.strip() if isinstance(value, str) else ""


def _handle(value):
    return _string(value).lstrip("@").lower()


def _url(value, *, origin=False):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f]", value):
        return False
    try:
        u = urlsplit(value)
        if not u.hostname or u.username is not None or u.port == 0:
            return False
        if origin and (u.path not in ("", "/") or u.query or u.fragment):
            return False
        return u.scheme == "https" or (origin and u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"))
    except ValueError:
        return False


def _cents(rate):
    try:
        amount = Decimal(str(rate))
    except InvalidOperation:
        raise Refused("Check booking rate") from None
    if (not amount.is_finite() or not 0 < amount <= 90071992547409
            or amount * 100 != int(amount * 100)):
        raise Refused("Check booking rate")
    return int(amount * 100)


def _terms(campaign, row, assets):
    if not isinstance(assets, list) or len(assets) > 12 or not all(_url(a) for a in assets):
        raise Refused("Use up to 12 HTTPS assets", 400)
    if not row.posts_owed or row.posts_owed < 1:
        raise Refused("Check post count")
    sounds = []
    if row.platform == "instagram":
        sounds = [campaign.insta_sound]
    else:
        sources = [campaign.official_sound or campaign.sound_id, *(campaign.additional_sounds or [])]
        for source in sources:
            if isinstance(source, str) and re.fullmatch("[0-9]{1,30}", source):
                source = "https://www.tiktok.com/music/-" + source
            if _url(source) and source not in sounds:
                sounds.append(source)
    if not sounds or not all(_url(s) for s in sounds):
        raise Refused("Add a valid sound link first")
    return dict(title=campaign.title, brief=(campaign.creator_brief or "").strip() or "Open creative",
                assets=assets, sounds=sounds, amount_cents=_cents(row.total_rate), posts_owed=row.posts_owed)


def _booking(session, campaign_id, name, platform, *, lock=False):
    # The roster writer may delete and reinsert every creator on each scrape.
    query = select(Creator).where(
        Creator.campaign_id == campaign_id, Creator.platform == platform,
        func.lower(func.ltrim(Creator.username, "@")) == name,
        Creator.status != "removed",
    )
    rows = session.scalars(query.with_for_update() if lock else query).all()
    if len(rows) != 1:
        raise Refused("No unique active booking")
    return rows[0]


def _paid(row):
    return _string(row.paid).lower() == "yes"


def _validate(campaign, row, offer):
    if campaign.completion_status == "completed" or _paid(row):
        raise Refused("Booking already closed")
    if offer and (offer.added_date != (row.added_date or "") or
                  _terms(campaign, row, offer.terms["assets"]) != offer.terms):
        raise Refused("Booking changed")


def _view(offer, row=None):
    return {**offer.terms, "booking_id": offer.booking_id, "revision": offer.revision,
            "username": offer.username, "platform": offer.platform, "accepted": bool(offer.creator_id),
            "posts_done": max(0, row.posts_done or 0) if row else 0, "paid": _paid(row) if row else False}


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@ugc_bp.post("/api/campaign/<slug>/ugc-offer")
def staff_offer(slug):
    data = _input()
    name, platform = _handle(data.get("username")), _string(data.get("platform"))
    action = data.get("action")
    if not name or platform not in ("instagram", "tiktok") or action not in ("status", "issue", "revoke"):
        raise Refused("Check booking and action", 400)
    with db.get_session() as session, session.begin():
        campaign = session.scalar(select(Campaign).filter_by(slug=slug).with_for_update())
        if campaign is None:
            raise Refused("Campaign unavailable", 404)
        offer = session.scalar(select(UGCOffer).filter_by(
            campaign_id=campaign.id, username=name, platform=platform, current_booking=True).with_for_update())
        if offer and offer.creator_id:
            if action != "status":
                raise Refused("Offer already accepted")
            return _response({"state": "accepted", "offer": _view(offer)})
        if action != "status" and data.get("revision") != (offer.revision if offer else None):
            raise Refused("Offer changed. Reopen it to check.")
        if action == "revoke":
            if offer:
                offer.token_digest = None
            return _response({"state": "revoked", "offer": _view(offer) if offer else None})
        row = _booking(session, campaign.id, name, platform, lock=True)
        if action == "status":
            if not offer:
                return _response({"state": "none"})
            state = "pending"
            if not offer.token_digest:
                state = "revoked"
            elif offer.expires_at <= time.time():
                state = "expired"
            else:
                try:
                    _validate(campaign, row, offer)
                except Refused:
                    state = "changed"
            return _response({"state": state, "offer": _view(offer)})
        base = _string(current_app.config.get("CREATOR_PORTAL_PUBLIC_BASE_URL"))
        if not _url(base, origin=True) or len(_string(current_app.config.get("PORTAL_UGC_KEY"))) < 32:
            raise Refused("Portal unavailable", 503)
        _validate(campaign, row, None)
        if (data.get("expected_posts", row.posts_owed) != row.posts_owed
                or data.get("expected_cents", _cents(row.total_rate)) != _cents(row.total_rate)):
            raise Refused("Booking changed. Reload the campaign.")
        if not offer:
            offer = UGCOffer(booking_id=str(uuid.uuid4()), campaign_id=campaign.id,
                             username=name, platform=platform)
            session.add(offer)
        offer.added_date = row.added_date or ""
        offer.terms = _terms(campaign, row, data.get("assets", []))
        offer.revision = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        offer.token_digest = _digest(token)
        offer.expires_at = int(time.time()) + LINK_LIFETIME
        return _response({"state": "pending", "url": base.rstrip("/") + "/#/ugc/" + token,
                          "offer": _view(offer)})


def _creator_id(data):
    value = _string(data.get("creator_id"))
    if not value or len(value) > 128:
        raise Refused("Missing creator", 400)
    return value


def _from_token(data, *, accept=False):
    token = data.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise Refused("Offer unavailable", 404)
    with db.get_session() as session, session.begin():
        # Lock in the same order as staff rotation, then re-read the token.
        by_token = select(UGCOffer).filter_by(token_digest=_digest(token))
        campaign_id = session.scalar(by_token.with_only_columns(UGCOffer.campaign_id))
        if campaign_id is None:
            raise Refused("Offer unavailable", 404)
        campaign = session.get(Campaign, campaign_id, with_for_update=True)
        offer = session.scalar(by_token.with_for_update())
        if not campaign or not offer or offer.expires_at <= time.time():
            raise Refused("Offer unavailable", 404)
        if not accept and offer.creator_id and data.get("creator_id") != offer.creator_id:
            raise Refused("Offer unavailable", 404)
        if accept:
            creator_id = _creator_id(data)
            if _handle(data.get("username")) != offer.username or data.get("platform") != offer.platform:
                raise Refused("Wrong account", 403)
            if data.get("revision") != offer.revision:
                raise Refused("Offer changed")
            if offer.creator_id and creator_id != offer.creator_id:
                raise Refused("Already claimed", 403)
        row = _booking(session, campaign.id, offer.username, offer.platform, lock=True)
        if not offer.creator_id:
            _validate(campaign, row, offer)
            if accept:
                offer.creator_id = creator_id
                offer.accepted_at = int(time.time())
        if accept:
            return _response(_view(offer, _same_booking(offer, row)))
        return _response(_view(offer))


@ugc_bp.post("/api/portal/ugc/lookup")
def lookup():
    return _from_token(_input(service=True))


@ugc_bp.post("/api/portal/ugc/accept")
def accept():
    return _from_token(_input(service=True), accept=True)


def _same_booking(offer, row):
    if (offer.added_date != (row.added_date or "") or offer.terms["posts_owed"] != row.posts_owed
            or _cents(row.total_rate) != offer.terms["amount_cents"]):
        raise Refused("Booking needs review")
    return row


@ugc_bp.post("/api/portal/ugc/history")
def history():
    owner = _creator_id(_input(service=True))
    with db.get_session() as session:
        offers = session.scalars(select(UGCOffer).filter_by(creator_id=owner)
                                 .order_by(UGCOffer.accepted_at.desc(), UGCOffer.booking_id)).all()
        result = []
        for offer in offers:
            try:
                if not offer.current_booking:
                    raise Refused("Booking removed")
                row = _booking(session, offer.campaign_id, offer.username, offer.platform)
                result.append(_view(offer, _same_booking(offer, row)))
            except Refused:
                result.append({**_view(offer), "status_unavailable": True})
        return _response({"offers": result})
