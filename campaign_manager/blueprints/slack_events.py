"""Slack Events API endpoint.

Receives event payloads from Slack's Events API and delegates to the
slack-bolt app for processing. Also handles the URL verification challenge
required during Slack app setup.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time

from flask import Blueprint, current_app, jsonify, request

log = logging.getLogger(__name__)

slack_events_bp = Blueprint("slack_events", __name__, url_prefix="/api/webhooks/slack")

_TS_RE = re.compile(r"^[0-9]{1,12}$")
_SIG_RE = re.compile(r"^v0=[0-9a-f]{64}$")


def _verify_slack_signature() -> tuple | None:
    """Verify Slack v0 HMAC-SHA256 signature.

    Returns a (response, status) tuple on failure, or None on success.
    Never logs the secret or raw body.
    """
    secret = current_app.config.get("SLACK_SIGNING_SECRET") or os.environ.get("SLACK_SIGNING_SECRET", "")
    if not secret:
        return jsonify({"error": "Slack signing unavailable"}), 503

    ts = request.headers.get("X-Slack-Request-Timestamp", "")
    sig = request.headers.get("X-Slack-Signature", "")

    if not _TS_RE.match(ts) or not _SIG_RE.match(sig):
        return jsonify({"error": "Invalid Slack signature"}), 401

    try:
        ts_int = int(ts)
        if abs(time.time() - ts_int) > 300:
            return jsonify({"error": "Invalid Slack signature"}), 401
    except (ValueError, OverflowError):
        return jsonify({"error": "Invalid Slack signature"}), 401

    body = request.get_data(cache=True)
    base = b"v0:" + ts.encode() + b":" + body
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, sig):
        return jsonify({"error": "Invalid Slack signature"}), 401

    return None


@slack_events_bp.post("/events")
def slack_events():
    """Handle Slack Events API requests."""
    failure = _verify_slack_signature()
    if failure is not None:
        return failure

    body = request.get_json(silent=True) or {}

    log.info("Slack event received: type=%s", body.get("type", "unknown"))

    # URL verification challenge (sent once during Slack app setup)
    if body.get("type") == "url_verification":
        return jsonify({"challenge": body.get("challenge", "")})

    # Log event details for debugging
    event = body.get("event", {})
    log.info(
        "Slack event detail: event_type=%s, channel=%s, text=%.80s, bot_id=%s, subtype=%s",
        event.get("type"),
        event.get("channel"),
        event.get("text", ""),
        event.get("bot_id"),
        event.get("subtype"),
    )

    # Delegate to slack-bolt handler
    from campaign_manager.services.slack_bot import get_slack_app
    slack_app = get_slack_app()

    if slack_app is None:
        log.error("Slack bot not initialized — missing SLACK_BOT_TOKEN or SLACK_SIGNING_SECRET")
        return jsonify({"error": "Slack bot not initialized"}), 503

    from slack_bolt.adapter.flask import SlackRequestHandler
    handler = SlackRequestHandler(slack_app)
    return handler.handle(request)


@slack_events_bp.get("/debug")
def slack_debug():
    """Debug endpoint to check Slack bot status and recent event log."""
    from campaign_manager.services.slack_bot import get_slack_app, get_event_log

    slack_app = get_slack_app()
    return jsonify({
        "bot_initialized": slack_app is not None,
        "token_set": bool(os.environ.get("SLACK_BOT_TOKEN")),
        "secret_set": bool(current_app.config.get("SLACK_SIGNING_SECRET") or os.environ.get("SLACK_SIGNING_SECRET")),
        "channel_configured": os.environ.get("SLACK_BOOKING_CHANNEL", ""),
        "anthropic_key_set": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "recent_events": get_event_log(),
    })
