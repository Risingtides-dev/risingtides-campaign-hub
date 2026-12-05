"""Network creator roster and campaign outreach endpoints."""
import logging
from datetime import datetime

import requests
from flask import Blueprint, current_app, jsonify, request

from campaign_manager import db
from campaign_manager.utils.hub_auth import guard_mutating_methods

log = logging.getLogger(__name__)

outreach_bp = Blueprint("outreach", __name__)
outreach_bp.before_request(guard_mutating_methods)


# ── Network CRUD ─────────────────────────────────────────────────────

@outreach_bp.route("/api/network", methods=["GET"])
def list_network():
    """List all creators in the network."""
    creators = db.get_network_creators()
    return jsonify(creators)


@outreach_bp.route("/api/network", methods=["POST"])
def add_to_network():
    """Add a creator to the network."""
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "request body must be an object"}), 400
    try:
        creator = db.add_network_creator(data)
        return jsonify({"ok": True, "creator": creator})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            return jsonify({"error": f"@{data['username'].strip().lstrip('@')} is already in the network"}), 409
        raise


@outreach_bp.route("/api/network/<username>", methods=["PUT"])
def edit_network_creator(username):
    """Edit a network creator."""
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "request body must be an object"}), 400
    try:
        result = db.update_network_creator(username, data)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not result:
        return jsonify({"error": "Creator not found"}), 404
    return jsonify({"ok": True, "creator": result})


@outreach_bp.route("/api/network/<username>", methods=["DELETE"])
def remove_from_network(username):
    """Remove a creator from the network."""
    if db.remove_network_creator(username):
        return jsonify({"ok": True})
    return jsonify({"error": "Creator not found"}), 404


# ── Campaign Outreach ────────────────────────────────────────────────

@outreach_bp.route("/api/campaign/<slug>/outreach", methods=["GET"])
def get_outreach(slug):
    """Get outreach state for a campaign: messages + network creators with in_outreach flags."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    campaign = db.get_campaign(slug)
    messages = db.get_outreach_messages(campaign_id)
    network = db.get_network_creators()

    # Mark which network creators are already in outreach
    outreach_usernames = {m["username"].lower() for m in messages}
    for nc in network:
        nc["in_outreach"] = nc["username"].lower() in outreach_usernames

    return jsonify({
        "campaign": campaign,
        "messages": messages,
        "network_creators": network,
        "templates": {
            "offer": 'Hey {creator}! We have a new campaign for {artist} - "{song}". Your rate would be ${rate} for {posts} post(s).\n\nLet me know if you\'re interested!',
        },
    })


@outreach_bp.route("/api/campaign/<slug>/outreach/add", methods=["POST"])
def add_to_outreach(slug):
    """Add creators to outreach as drafts."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    data = request.get_json(force=True, silent=True)
    if isinstance(data, dict):
        creators = data.get("creators")
    elif isinstance(data, list):
        creators = data
    else:
        return jsonify({"error": "body must be a list or {creators: [...]}"}), 400
    try:
        added = db.add_outreach_messages(campaign_id, creators)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "added": len(added), "messages": added})


@outreach_bp.route("/api/campaign/<slug>/outreach/remove", methods=["POST"])
def remove_from_outreach(slug):
    """Remove a draft outreach message."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    data = request.get_json(force=True)
    username = data.get("username", "")
    if db.remove_outreach_message(campaign_id, username):
        return jsonify({"ok": True})
    return jsonify({"error": "Message not found or not a draft"}), 404


def _personalize(template, username, campaign, msg):
    return (
        (template or "")
        .replace("{creator}", username)
        .replace("{artist}", campaign.get("artist", "") or "")
        .replace("{song}", campaign.get("song", "") or "")
        .replace("{rate}", f"{msg['rate_offered']:.2f}")
        .replace("{posts}", str(msg["posts_offered"]))
    )


@outreach_bp.route("/api/campaign/<slug>/outreach/mark-sent", methods=["POST"])
def mark_outreach_sent(slug):
    """Record that outreach to the selected drafts was sent outside the Hub.

    Outreach DMs are sent by the operator with their own tooling. This route
    only moves drafts to ``sent`` and stores the personalized message and
    ``sent_at``; it makes no outbound request of any kind.
    """
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    data = request.get_json(force=True, silent=True) or {}
    usernames = data.get("usernames")
    if not isinstance(usernames, list) or not usernames:
        return jsonify({"error": "usernames is required"}), 400
    message_template = data.get("message_template", "") or ""
    campaign = db.get_campaign(slug) or {}

    sent = []
    errors = []
    seen = set()
    for raw in usernames:
        username = str(raw or "").lstrip("@").strip()
        if not username or username.lower() in seen:
            continue
        seen.add(username.lower())
        msg = db.get_outreach_message(campaign_id, username)
        if not msg:
            errors.append({"username": username, "error": "No outreach message"})
            continue
        if msg["status"] != "draft":
            errors.append({"username": username, "error": f"Not a draft (status: {msg['status']})"})
            continue
        db.update_outreach_message(campaign_id, msg["username"], {
            "status": "sent",
            "message_text": _personalize(message_template, msg["username"], campaign, msg),
            "sent_at": datetime.now(),
        })
        sent.append(msg["username"])

    if not sent:
        return jsonify({
            "ok": False,
            "error": "No draft messages to mark as sent",
            "sent": sent,
            "errors": errors,
        }), 400
    return jsonify({"ok": True, "sent": sent, "errors": errors})


@outreach_bp.route("/api/campaign/<slug>/outreach/status", methods=["GET"])
def outreach_status(slug):
    """Get current outreach status with counts."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    messages = db.get_outreach_messages(campaign_id)
    counts = {}
    for m in messages:
        status = m["status"]
        counts[status] = counts.get(status, 0) + 1

    return jsonify({"messages": messages, "counts": counts})


@outreach_bp.route("/api/campaign/<slug>/outreach/confirm", methods=["POST"])
def confirm_outreach_endpoint(slug):
    """Confirm an outreach (accept and add creator to campaign)."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    data = request.get_json(force=True)
    username = data.get("username", "")
    result = db.confirm_outreach(campaign_id, username)
    if not result:
        return jsonify({"error": "Outreach message not found"}), 404
    return jsonify({"ok": True, "message": result})


@outreach_bp.route("/api/campaign/<slug>/outreach/send", methods=["POST"])
def send_outreach(slug):
    """Send draft outreach messages through the configured ManyChat provider."""
    campaign_id = db.get_campaign_id(slug)
    if not campaign_id:
        return jsonify({"error": "Campaign not found"}), 404

    manychat_key = current_app.config.get("MANYCHAT_API_KEY", "")
    if not isinstance(manychat_key, str) or not manychat_key.strip():
        return jsonify({"ok": False, "error": "Outreach delivery is not configured", "sent": [], "errors": []}), 503

    data = request.get_json(force=True, silent=True)
    message_template = data.get("message_template") if isinstance(data, dict) else None
    if not isinstance(message_template, str) or not message_template.strip():
        return jsonify({"ok": False, "error": "message_template is required", "sent": [], "errors": []}), 400
    campaign = db.get_campaign(slug) or {}

    messages = db.get_outreach_messages(campaign_id)
    drafts = [m for m in messages if m["status"] == "draft"]
    network = {nc["username"].lower(): nc for nc in db.get_network_creators()}

    sent = []
    errors = []

    for msg in drafts:
        username = msg["username"]
        nc = network.get(username.lower())

        if not nc or not nc.get("manychat_subscriber_id"):
            errors.append({"username": username, "error": "No ManyChat subscriber ID"})
            continue

        subscriber_id = nc["manychat_subscriber_id"]
        personalized = _personalize(message_template, username, campaign, msg)

        if not db.claim_outreach_delivery(campaign_id, username, personalized):
            continue

        confirmed = False
        try:
            resp = requests.post(
                "https://api.manychat.com/fb/sending/sendContent",
                headers={
                    "Authorization": f"Bearer {manychat_key.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "subscriber_id": subscriber_id,
                    "data": {"version": "v2", "content": {"messages": [{"type": "text", "text": personalized}]}},
                },
                timeout=10,
                allow_redirects=False,
            )
            if resp.status_code == 200:
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and body.get("status") == "success":
                    confirmed = True
                else:
                    errors.append({"username": username, "error": "Delivery acceptance was not confirmed; reconcile before retry"})
            else:
                log.warning("ManyChat delivery failed for %s: HTTP %s", username, resp.status_code)
                errors.append({"username": username, "error": f"ManyChat API error: {resp.status_code}"})
        except requests.RequestException:
            log.warning("ManyChat delivery exception for %s", username)
            errors.append({"username": username, "error": "Delivery outcome unknown; reconcile before retry"})

        settled = db.finish_outreach_delivery(campaign_id, username, confirmed)
        if not settled:
            errors.append({"username": username, "error": "Delivery outcome unknown; reconcile before retry"})
        elif confirmed:
            sent.append(username)

    return jsonify({"ok": bool(sent), "sent": sent, "errors": errors})
