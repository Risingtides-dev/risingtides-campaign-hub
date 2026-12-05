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
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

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


# -- App-wide gate -----------------------------------------------------------
#
# Every POST/PUT/PATCH/DELETE needs the Hub write key, EXCEPT endpoints that
# authenticate themselves with their own fail-closed mechanism:
#   - creator payout link routes: body token + per-IP rate limit
#   - payout admin and batch routes: PAYOUT_ADMIN_KEY
#   - Slack events: Slack request signature
#   - staff sign-in and sign-out: the team password (staff_access.auth_bp)
#   - Notion intake webhook: NOTION_WEBHOOK_SECRET
# Reads are unchanged by default; a few reads that leak PII or debug data
# always need the key, and HUB_READ_KEY_REQUIRED=true gates the rest of
# /api/* reads (the control-plane Worker's two reads stay open even then).

SELF_AUTHENTICATED_ENDPOINTS = frozenset({
    "payouts.payout_lookup",
    "payouts.creator_dashboard",
    "payouts.payout_submit",
    "slack_events.slack_events",
    "webhooks.notion_webhook",
})
SELF_AUTHENTICATED_PREFIXES = ("payouts.admin_", "payout_batches.", "staff_auth.")

WORKER_READ_PATHS = frozenset({"/api/campaigns", "/api/campaigns/captions"})

ALWAYS_KEYED_READ_ENDPOINTS = frozenset({
    "campaigns.api_paypal",
    "campaigns.get_cobrand_raw",
    "slack_events.slack_debug",
})


def self_authenticated(endpoint: str | None) -> bool:
    endpoint = endpoint or ""
    return endpoint in SELF_AUTHENTICATED_ENDPOINTS or endpoint.startswith(SELF_AUTHENTICATED_PREFIXES)


def read_gate_enabled() -> bool:
    return (os.environ.get("HUB_READ_KEY_REQUIRED") or "").strip().lower() in ("1", "true", "yes")


def _gate_decision():
    method = request.method
    if method == "OPTIONS":
        return None  # CORS preflight carries no credentials
    endpoint = request.endpoint
    if method in MUTATING_METHODS:
        if self_authenticated(endpoint):
            return None
        return hub_write_guard()
    if endpoint in ALWAYS_KEYED_READ_ENDPOINTS:
        return hub_write_guard()
    if (read_gate_enabled() and request.path.startswith("/api/")
            and request.path not in WORKER_READ_PATHS and not self_authenticated(endpoint)):
        return hub_write_guard()
    return None


def install_write_gate(app) -> None:
    """Register the app-wide gate. Always on; fails closed without HUB_WRITE_KEY."""
    app.before_request(_gate_decision)
