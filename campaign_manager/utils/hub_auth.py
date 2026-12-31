"""Hub write-key guard.

Protects mutating routes from unauthenticated callers.  The key is set via
``HUB_WRITE_KEY`` (stripped); callers send it in ``X-Hub-Write-Key``.

Failure model (closed by default):
  503 hub_write_unconfigured  — key absent or shorter than 32 chars
  429                         — per-IP brute-force limit (10 per 600 s)
  401                         — key wrong or header missing
"""
from __future__ import annotations

import hmac
import logging
import os
from functools import wraps

from flask import g, jsonify, request, session

from campaign_manager.utils.rate_limit import SlidingWindowLimiter, client_ip

log = logging.getLogger(__name__)

WRITE_KEY_HEADER = "X-Hub-Write-Key"
MIN_KEY_LENGTH = 32
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_failure_limiter = SlidingWindowLimiter(max_events=10, window_seconds=600)


def configured_key() -> str:
    return (os.environ.get("HUB_WRITE_KEY") or "").strip()


def presented_key_valid(key: str) -> bool:
    supplied = request.headers.get(WRITE_KEY_HEADER, "")
    return hmac.compare_digest(supplied.encode(), key.encode())


def hub_write_guard():
    """Check the write key; return a (response, status) tuple on failure, else None."""
    key = configured_key()
    if not key or len(key) < MIN_KEY_LENGTH:
        return jsonify({
            "error": "Hub write key is not configured.",
            "code": "hub_write_unconfigured",
        }), 503

    ip = client_ip()
    if not presented_key_valid(key):
        if not _failure_limiter.allow(ip):
            return jsonify({"error": "Too many failed attempts."}), 429
        log.warning("hub write key rejected from %s", ip)
        return jsonify({"error": "X-Hub-Write-Key does not match.", "code": "unauthorized"}), 401

    return None


def require_hub_write_key(fn):
    """Decorator: check the write key before the route handler runs."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        result = hub_write_guard()
        if result is not None:
            return result
        return fn(*args, **kwargs)
    return wrapper


def guard_mutating_methods():
    """before_request hook: apply the write-key guard to non-safe HTTP methods."""
    if request.method in SAFE_METHODS:
        return None
    return hub_write_guard()


# Mutating endpoints with their own independent credential checks.
WRITE_GATE_EXEMPT_ENDPOINTS = frozenset({
    "ugc.lookup", "ugc.accept", "ugc.history",  # X-Portal-Key
    "payouts.payout_lookup",    # creator link token
    "payouts.creator_dashboard",  # creator link token
    "payouts.payout_submit",    # creator link token
    "slack_events.slack_events",  # Slack v0 signature
    "webhooks.notion_webhook",  # NOTION_WEBHOOK_SECRET
    "sound_assignments.operator_login",    # operator password and origin
    "sound_assignments.operator_session",  # signed operator session cookie
    "sound_assignments.operator_logout",   # operator session, origin and CSRF
})
# Payout admin key and staff sign-in/sign-out.
WRITE_GATE_EXEMPT_PREFIXES = ("payouts.admin_", "payout_batches.", "staff_auth.")


def write_gate_exempt(endpoint: str) -> bool:
    return endpoint in WRITE_GATE_EXEMPT_ENDPOINTS or endpoint.startswith(WRITE_GATE_EXEMPT_PREFIXES)


# Read-gate extra own-auth exemptions beyond write_gate_exempt (read gate only;
# does NOT remove write-key protection from these endpoints).
_READ_GATE_OWN_AUTH_EXTRAS = frozenset({
    "webhooks.notion_sync",  # POST-only; write gate still requires the Hub key
})

# Existing SPA operations delegated by a verified, same-origin staff session.
# Keep server-only operations out; new routes require explicit review here.
STAFF_WRITE_OPERATIONS = {
    "POST": frozenset("""
        ugc.staff_offer
        campaigns.create_campaign campaigns.set_dashboard_sent campaigns.set_creator_brief
        campaigns.edit_campaign campaigns.refresh_stats campaigns.add_creator campaigns.edit_creator
        campaigns.toggle_paid campaigns.remove_creator campaigns.create_tracker
        campaigns.restore_removed_post
        chartmetric.set_pop_score_track chartmetric.set_pop_score_override
        internal.add_creators internal.trigger_scrape internal.scrape_start internal.create_group
        internal.add_members inbox.inbox_add inbox.inbox_approve inbox.inbox_dismiss webhooks.notion_sync
        outreach.add_to_network outreach.add_to_outreach outreach.remove_from_outreach
        outreach.mark_outreach_sent outreach.confirm_outreach_endpoint
        trackers.create_tracker trackers.restore_tracker_endpoint trackers.create_tracker_group
        creator_library.add_creator creator_library.create_niche creator_library.apply_niche
        creator_library.merge_niche creator_library.refresh_stats scrape_tasks.trigger_scrape_task
        scrape_tasks.mark_tracked scrape_tasks.unmark_tracked scrape_tasks.mark_campaign_tracked
        scrape_tasks.dismiss scrape_tasks.undismiss sound_assignments.add_song
        sound_assignments.sync_sounds sound_assignments.send_to_poster sound_assignments.send_to_all
    """.split()),
    "PUT": frozenset("""campaigns.set_campaign_sound_link campaigns.set_cobrand_links
        outreach.edit_network_creator creator_library.set_creator_niches""".split()),
    "PATCH": frozenset("""campaigns.update_creator_niches trackers.update_tracker
        creator_library.patch_creator creator_library.rename_niche""".split()),
    "DELETE": frozenset("""internal.remove_creator internal.delete_group internal.remove_member
        outreach.remove_from_network trackers.archive_tracker_endpoint trackers.delete_tracker_group
        creator_library.delete_niche sound_assignments.remove_song""".split()),
}


def install_write_gate(app) -> None:
    """Require the Hub write key on every non-exempt mutating request.

    Registered after staff access so sign-in, origin and service-grant
    checks answer first. Verified staff sessions delegate only existing SPA
    operations; the server supplies the key to this gate and existing guards.
    """

    @app.before_request
    def require_hub_write_key_for_mutations():
        endpoint = request.endpoint
        if request.method in SAFE_METHODS or not endpoint or write_gate_exempt(endpoint):
            return None
        if (getattr(g, "hub_staff_email", None)
                and endpoint in STAFF_WRITE_OPERATIONS.get(request.method, ())
                and WRITE_KEY_HEADER not in request.headers):
            key = configured_key()
            if len(key) >= MIN_KEY_LENGTH:
                # The same PATCH also supports server-only upstream renames.
                body = request.get_json(silent=True) if endpoint == "trackers.update_tracker" else None
                if endpoint != "trackers.update_tracker" or (
                    isinstance(body, dict) and body and body.keys() <= {"group_id", "campaign_slug"}
                ):
                    request.environ["HTTP_X_HUB_WRITE_KEY"] = key
        elif (endpoint.startswith("sound_assignments.") and WRITE_KEY_HEADER not in request.headers
                and session.get("sound_operator")):
            # An operator session lends the key to this gate only. The blueprint
            # gate still demands the live session, same Origin and CSRF token.
            key = configured_key()
            if len(key) >= MIN_KEY_LENGTH:
                request.environ["HTTP_X_HUB_WRITE_KEY"] = key
                g.hub_operator_delegated = True
        return hub_write_guard()


# Sensitive reads that always require the Hub key.
READ_GATE_ALWAYS_ENDPOINTS = frozenset({
    "campaigns.api_paypal",          # /api/paypal/<username>
    "campaigns.get_cobrand_raw",     # /api/campaign/<slug>/cobrand/raw
    "slack_events.slack_debug",      # /api/webhooks/slack/debug
})
# Exact paths read by the Worker; exempt from the Hub key only, not from staff auth.
READ_GATE_OPEN_PATHS = frozenset({"/api/campaigns", "/api/campaigns/captions"})
READ_GATE_METHODS = frozenset({"GET", "HEAD"})


def _read_key_required() -> bool:
    """True when HUB_READ_KEY_REQUIRED opts other /api/ reads into the Hub key."""
    return (os.environ.get("HUB_READ_KEY_REQUIRED") or "").strip().lower() in {"1", "true", "yes"}


def install_read_gate(app) -> None:
    """Require the Hub key on sensitive GET/HEAD reads, and on all /api/ reads when opted in.

    Register after staff access so sign-in, grants and redaction answer first.
    Own-auth endpoints, health, OPTIONS and non-read methods are untouched.
    """

    @app.before_request
    def require_hub_key_for_reads():
        endpoint = request.endpoint
        if request.method not in READ_GATE_METHODS or not endpoint:
            return None
        if endpoint in READ_GATE_ALWAYS_ENDPOINTS:
            return hub_write_guard()
        if (not _read_key_required() or not request.path.startswith("/api/")
                or request.path.rstrip("/") in READ_GATE_OPEN_PATHS
                or endpoint == "health.health"
                or write_gate_exempt(endpoint)
                or endpoint in _READ_GATE_OWN_AUTH_EXTRAS):
            return None
        return hub_write_guard()
