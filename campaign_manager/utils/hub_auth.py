"""Hub write-key guard and API read gate.

HUB_WRITE_KEY guards mutations and three always-keyed reads (paypal, cobrand/raw,
slack/debug). HUB_READ_KEY_REQUIRED=1 extends the guard to all other /api/* GETs.
503 = key unset/short; 429 = brute-force limit; 401 = wrong/missing key.
"""
from __future__ import annotations

import hmac
import logging
import os
from functools import wraps

from flask import jsonify, request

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


# ---------------------------------------------------------------------------
# Read gate
# ---------------------------------------------------------------------------

# These three GET endpoints always require the write key, regardless of the
# HUB_READ_KEY_REQUIRED flag, because they expose paypal addresses, raw Cobrand
# auth tokens, or internal Slack secrets.
ALWAYS_KEYED_READS = frozenset({
    "campaigns.api_paypal",
    "campaigns.get_cobrand_raw",
    "slack_events.slack_debug",
})

# Worker caller paths exempt from the optional Hub key (not from staff auth or redaction).
_WORKER_PATHS = frozenset({"/api/campaigns", "/api/campaigns/captions"})

# Endpoints with their own authentication layer — exempt from the read key so they
# can respond with their own 401/503 rather than a Hub key error.
_OWN_AUTH_PREFIXES = ("payouts.admin_", "payout_batches.", "staff_auth.")
_OWN_AUTH_EXACT = frozenset({
    "payouts.payout_lookup",
    "payouts.creator_dashboard",
    "payouts.payout_submit",
    "slack_events.slack_events",
    "webhooks.notion_webhook",
    "webhooks.notion_sync",
    "health.health",
})


def _read_key_required() -> bool:
    raw = (os.environ.get("HUB_READ_KEY_REQUIRED") or "").strip().lower()
    return raw in ("1", "true", "yes")


def install_read_gate(app) -> None:
    """Register a before_request hook that gates sensitive API reads with the Hub write key.

    Three endpoints always require the key regardless of HUB_READ_KEY_REQUIRED:
        GET /api/paypal/<username>              (campaigns.api_paypal)
        GET /api/campaign/<slug>/cobrand/raw    (campaigns.get_cobrand_raw)
        GET /api/webhooks/slack/debug           (slack_events.slack_debug)

    When HUB_READ_KEY_REQUIRED is 1/true/yes, all other GET/HEAD /api/* requests
    also require the key, except the Worker caller paths (/api/campaigns,
    /api/campaigns/captions) and endpoints with their own authentication.

    OPTIONS and non-read methods are untouched.
    """

    @app.before_request
    def _read_gate():
        if request.method not in ("GET", "HEAD"):
            return None

        endpoint = request.endpoint or ""

        # Always-keyed reads: require the write key unconditionally.
        if endpoint in ALWAYS_KEYED_READS:
            return hub_write_guard()

        # Opt-in read gating is disabled by default.
        if not _read_key_required():
            return None

        # Only gate /api/* paths.
        if not request.path.startswith("/api/"):
            return None

        # Health is always outside the gate.
        if endpoint == "health.health":
            return None

        # Worker paths are exempt from the Hub key (not from staff auth or redaction).
        if request.path.rstrip("/") in _WORKER_PATHS:
            return None

        # Independently authenticated endpoints keep their own auth mechanism.
        if endpoint.startswith(_OWN_AUTH_PREFIXES) or endpoint in _OWN_AUTH_EXACT:
            return None

        return hub_write_guard()
