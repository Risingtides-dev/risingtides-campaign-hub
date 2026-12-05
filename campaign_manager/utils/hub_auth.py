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


# Endpoints with their own independent authentication — bypassed by the global gate.
_WRITE_GATE_EXEMPT = frozenset({
    # Creator public endpoints authenticated by the creator's link token.
    "payouts.payout_lookup",
    "payouts.creator_dashboard",
    "payouts.payout_submit",
    # Slack events: authenticated by Slack HMAC v0 signature.
    "slack_events.slack_events",
    # Notion webhook: authenticated by X-Notion-Webhook-Secret.
    "webhooks.notion_webhook",
})

# Endpoint prefixes that bypass the global gate (each blueprint uses its own key).
_WRITE_GATE_EXEMPT_PREFIXES = (
    "payouts.admin_",    # payout admin key (X-Payout-Admin-Key)
    "payout_batches.",   # same payout admin key
    "staff_auth.",       # the auth endpoints themselves (login / logout / session)
)


def install_write_gate(app):
    """Register an app-level before_request hook that requires the write key on
    all non-safe, non-exempt mutations.

    Call this after staff_access.install(app) so the staff gate runs first.
    """
    @app.before_request
    def _write_gate():
        if request.method in SAFE_METHODS:
            return None
        endpoint = request.endpoint or ""
        if endpoint in _WRITE_GATE_EXEMPT:
            return None
        if endpoint.startswith(_WRITE_GATE_EXEMPT_PREFIXES):
            return None
        return hub_write_guard()
