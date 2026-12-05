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


# Mutating endpoints with their own independent credential checks.
WRITE_GATE_EXEMPT_ENDPOINTS = frozenset({
    "payouts.payout_lookup",    # creator link token
    "payouts.creator_dashboard",  # creator link token
    "payouts.payout_submit",    # creator link token
    "slack_events.slack_events",  # Slack v0 signature
    "webhooks.notion_webhook",  # NOTION_WEBHOOK_SECRET
})
# Payout admin key and staff sign-in/sign-out.
WRITE_GATE_EXEMPT_PREFIXES = ("payouts.admin_", "payout_batches.", "staff_auth.")


def write_gate_exempt(endpoint: str) -> bool:
    return endpoint in WRITE_GATE_EXEMPT_ENDPOINTS or endpoint.startswith(WRITE_GATE_EXEMPT_PREFIXES)


def install_write_gate(app) -> None:
    """Require the Hub write key on every non-exempt mutating request.

    Registered after staff access so sign-in, origin and service-grant
    checks answer first; this hook only adds the key requirement.
    """

    @app.before_request
    def require_hub_write_key_for_mutations():
        endpoint = request.endpoint
        if request.method in SAFE_METHODS or not endpoint or write_gate_exempt(endpoint):
            return None
        return hub_write_guard()
