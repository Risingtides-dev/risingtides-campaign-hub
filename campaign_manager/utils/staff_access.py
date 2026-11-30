"""Protect the internal Hub on every hostname, independently of the client API."""
from __future__ import annotations

import hmac
import json

from flask import g, jsonify, request
from slack_sdk.signature import SignatureVerifier


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CREATOR_ENDPOINTS = frozenset({
    "payouts.payout_lookup", "payouts.creator_dashboard", "payouts.payout_submit",
})


def _service_grants(raw, routes):
    try:
        configured = json.loads(raw)
        grants = []
        used_keys = set()
        if not isinstance(configured, dict):
            raise ValueError
        for grant in configured.values():
            key = grant["key"]
            operations = grant["operations"]
            if not isinstance(key, str) or len(key) < 32 or key in used_keys:
                raise ValueError
            if not isinstance(operations, list) or not operations:
                raise ValueError
            if not set(operations) <= routes:
                raise ValueError
            used_keys.add(key)
            grants.append((key, frozenset(operations)))
        return grants
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Invalid HUB_STAFF_SERVICE_GRANTS configuration") from None


def _matches(supplied, expected):
    return hmac.compare_digest((supplied or "").encode(), expected.encode())


def _browser_public_path():
    path = request.path
    return request.endpoint == "serve_frontend" and request.method in SAFE_METHODS and (
        path.rstrip("/") in {"/creator", "/payout"}
        or path == "/favicon.svg" or path.startswith("/assets/")
    )


def _same_origin():
    if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
        return False
    return request.headers.get("Origin") == f"https://{request.host}"


def _error(message, status, *, challenge=False):
    response = jsonify(error=message)
    if challenge:
        response.headers["WWW-Authenticate"] = 'Basic realm="Campaign Hub", charset="UTF-8"'
    return response, status


def install(app):
    if not app.config["HUB_STAFF_AUTH_ENABLED"]:
        return

    username = app.config["HUB_STAFF_USERNAME"]
    password = app.config["HUB_STAFF_PASSWORD"]
    operations = {
        f"{method} {rule.endpoint}"
        for rule in app.url_map.iter_rules()
        if rule.endpoint != "serve_frontend"
        for method in (rule.methods or ())
        if method not in {"HEAD", "OPTIONS"}
    }
    grants = _service_grants(app.config["HUB_STAFF_SERVICE_GRANTS"], operations)
    slack_secret = app.config.get("SLACK_SIGNING_SECRET")
    slack_signatures = SignatureVerifier(slack_secret) if slack_secret else None

    @app.before_request
    def require_staff_access():
        endpoint = request.endpoint or ""
        if endpoint == "health.health" or _browser_public_path():
            return None
        if request.method == "OPTIONS" and getattr(request.url_rule, "provide_automatic_options", False):
            return None
        if endpoint in CREATOR_ENDPOINTS:
            return None
        if endpoint.startswith(("payouts.admin_", "payout_batches.")):
            # The payout blueprints require their own scoped admin key.
            return None
        g.hub_staff_protected = True
        if endpoint == "slack_events.slack_events":
            if slack_signatures is None:
                return _error("Slack webhook unavailable", 503)
            try:
                valid = slack_signatures.is_valid_request(request.get_data(cache=True), request.headers)
            except (ValueError, OverflowError):
                valid = False
            return None if valid else _error("Invalid Slack signature", 401)

        credentials = request.authorization
        if credentials and credentials.type == "bearer":
            method = "GET" if request.method == "HEAD" else request.method
            operation = f"{method} {endpoint}"
            if any(operation in allowed and _matches(credentials.token, key) for key, allowed in grants):
                return None
        if credentials and credentials.type == "basic" and len(password) >= 32:
            if _matches(credentials.username, username) and _matches(credentials.password, password):
                if request.method not in SAFE_METHODS and not _same_origin():
                    return _error("Staff writes require a same-origin request", 403)
                return None
        if not username or len(password) < 32:
            return _error("Staff access unavailable", 503)
        return _error("Staff authentication required", 401, challenge=endpoint == "serve_frontend")

    @app.after_request
    def prevent_staff_caching(response):
        if getattr(g, "hub_staff_protected", False):
            response.headers["Cache-Control"] = "no-store"
        return response
