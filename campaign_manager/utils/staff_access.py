"""Protect the internal Hub on every hostname, independently of the client API.

People sign in with a company email address and the team password, the same
model as the finance dashboard, and get a signed HttpOnly session cookie.
Integrations send a scoped bearer key. Operations listed in
``HUB_STAFF_OPEN_OPERATIONS`` stay reachable without either until their
caller has a key; every use of one is logged so the list can shrink to empty.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
import time
from urllib.parse import quote

from flask import Blueprint, current_app, g, jsonify, redirect, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from slack_sdk.signature import SignatureVerifier

from campaign_manager.utils.rate_limit import SlidingWindowLimiter, client_ip

log = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CREATOR_ENDPOINTS = frozenset({
    "payouts.payout_lookup", "payouts.creator_dashboard", "payouts.payout_submit",
})
SESSION_COOKIE = "rt_hub_session"
MIN_PASSWORD_LENGTH = 8
SIGN_IN_HEADER = "X-Hub-Auth"
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PUBLIC_PAGES = frozenset({"/creator", "/payout", "/login"})
PUBLIC_STATIC_PREFIXES = ("/assets/", "/fonts/")
PUBLIC_STATIC_FILES = frozenset({"/favicon.svg"})
# Per-app home of the validated grants, so the Hub write gate can recognise a
# request this layer authenticates without re-parsing configuration.
_GRANTS_EXTENSION = "hub_staff_grants"

# Payment and contact fields never go to a caller without credentials, even on
# an open operation. Integrations that need them must use a grant. Campaign
# budgets stay for now: the posting control plane and ShipStream weight
# campaigns by budget.total and send no key yet. "paid" also drops budget.paid.
REDACTED_FIELDS = frozenset({
    "client_email", "paid", "payment_date", "paypal_email",
    "per_post_rate", "total_rate",
})

# Every sign-in attempt from one address counts; ten per quarter hour is ample
# for a person and slows guessing of the shared team password.
_sign_in_attempts = SlidingWindowLimiter(max_events=10, window_seconds=15 * 60)

auth_bp = Blueprint("staff_auth", __name__)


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


def _open_operations(raw, routes):
    try:
        configured = json.loads(raw)
        if not isinstance(configured, list) or not all(isinstance(op, str) for op in configured):
            raise ValueError
        if not set(configured) <= routes:
            raise ValueError
        return frozenset(configured)
    except (TypeError, ValueError):
        raise RuntimeError("Invalid HUB_STAFF_OPEN_OPERATIONS configuration") from None


def _matches(supplied, expected):
    return hmac.compare_digest((supplied or "").encode(), expected.encode())


def _allowed_domains():
    raw = current_app.config.get("HUB_STAFF_EMAIL_DOMAINS") or ""
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def _allowed_email(email):
    if not EMAIL_RE.match(email):
        return False
    return email.rsplit("@", 1)[1] in _allowed_domains()


def _serializer():
    # The team password is part of the signing salt, so changing it signs
    # everyone out. Nothing derived from it is readable in the cookie.
    password = current_app.config.get("HUB_STAFF_PASSWORD") or ""
    salt = "hub-staff-session:" + hashlib.sha256(password.encode()).hexdigest()
    return URLSafeTimedSerializer(current_app.secret_key, salt=salt)


def _session_max_age():
    return int(current_app.config.get("HUB_STAFF_SESSION_DAYS") or 7) * 24 * 60 * 60


def _session_email():
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        payload = _serializer().loads(token, max_age=_session_max_age())
    except BadSignature:
        return None
    email = payload.get("email") if isinstance(payload, dict) else None
    return email if isinstance(email, str) and _allowed_email(email) else None


def _password_configured():
    return len(current_app.config.get("HUB_STAFF_PASSWORD") or "") >= MIN_PASSWORD_LENGTH


def enabled():
    return bool(current_app.config.get("HUB_STAFF_AUTH_ENABLED"))


def _operation_name(endpoint):
    method = "GET" if request.method == "HEAD" else request.method
    return f"{method} {endpoint}"


def staff_credentials_valid():
    """True when this request carries a credential this layer accepts for this
    exact operation: a bearer service grant that covers it, or, with a
    configured password, a valid staff session cookie.  Open operations do not
    count; they are reachable without credentials by definition.

    The Hub write gate uses this so a signed-in person or a granted
    integration never needs the server-only write key.  A cookie write still
    has to pass ``require_staff_access``, which applies the same-origin rule.
    """
    if not enabled():
        return False
    credentials = request.authorization
    if credentials and credentials.type == "bearer":
        stored = current_app.extensions.get(_GRANTS_EXTENSION) or {}
        if any(_operation_name(request.endpoint or "") in allowed
               and _matches(credentials.token, key) for key, allowed in stored.get("grants", ())):
            return True
    return _password_configured() and bool(_session_email())


def _browser_public_path():
    path = request.path
    return request.endpoint == "serve_frontend" and request.method in SAFE_METHODS and (
        path.rstrip("/") in PUBLIC_PAGES
        or path in PUBLIC_STATIC_FILES or path.startswith(PUBLIC_STATIC_PREFIXES)
    )


def _same_origin():
    if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
        return False
    return request.headers.get("Origin") == f"https://{request.host}"


def _error(message, status, *, sign_in=False):
    response = jsonify(error=message)
    if sign_in:
        # Lets the staff app tell "your session ended" from other 401s.
        response.headers[SIGN_IN_HEADER] = "sign-in"
    return response, status


def _sign_in_redirect():
    target = request.full_path.rstrip("?") or "/"
    if not target.startswith("/") or target.startswith("//"):
        target = "/"
    return redirect(f"/login?next={quote(target, safe='')}", 302)


@auth_bp.post("/api/auth/login")
def login():
    if not current_app.config["HUB_STAFF_AUTH_ENABLED"]:
        return jsonify(error="Sign-in is not enabled"), 404
    if not _password_configured():
        return jsonify(error="Sign-in is unavailable"), 503
    if not _same_origin():
        return jsonify(error="Sign in from the Campaign Hub page"), 403
    if not _sign_in_attempts.allow(client_ip()):
        return jsonify(error="Too many sign-in attempts. Try again in 15 minutes."), 429

    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    if not _allowed_email(email):
        domain = (_allowed_domains() or ["risingtidesent.com"])[0]
        return jsonify(error=f"Use your @{domain} email address."), 401
    if not _matches(password, current_app.config["HUB_STAFF_PASSWORD"]):
        log.info("hub sign-in rejected: wrong password for %s from %s", email, client_ip())
        return jsonify(error="Incorrect password."), 401

    response = jsonify(email=email)
    response.set_cookie(
        SESSION_COOKIE, _serializer().dumps({"email": email}),
        max_age=_session_max_age(), secure=True, httponly=True, samesite="Lax", path="/",
    )
    log.info("hub sign-in: %s from %s", email, client_ip())
    return response


@auth_bp.post("/api/auth/logout")
def logout():
    response = jsonify(ok=True)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
    return response


@auth_bp.get("/api/auth/session")
def session():
    enabled = bool(current_app.config["HUB_STAFF_AUTH_ENABLED"])
    response = jsonify(enabled=enabled, email=_session_email() if enabled else None)
    response.headers["Cache-Control"] = "no-store"
    return response


def _redact(value):
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items() if k not in REDACTED_FIELDS}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


class _OpenUseLog:
    """Log each open operation's callers at most once per ten minutes."""

    def __init__(self, interval=600):
        self.interval = interval
        self._last = {}
        self._lock = threading.Lock()

    def record(self, operation):
        agent = request.headers.get("User-Agent", "")[:80]
        key = (operation, agent)
        now = time.monotonic()
        with self._lock:
            if now - self._last.get(key, -self.interval) < self.interval:
                return
            self._last[key] = now
        log.info("hub open operation used without credentials: %s ua=%r ip=%s",
                 operation, agent, client_ip())


def install(app):
    app.register_blueprint(auth_bp)
    if not app.config["HUB_STAFF_AUTH_ENABLED"]:
        return

    operations = {
        f"{method} {rule.endpoint}"
        for rule in app.url_map.iter_rules()
        if rule.endpoint != "serve_frontend"
        for method in (rule.methods or ())
        if method not in {"HEAD", "OPTIONS"}
    }
    grants = _service_grants(app.config["HUB_STAFF_SERVICE_GRANTS"], operations)
    app.extensions[_GRANTS_EXTENSION] = {"grants": grants}
    open_operations = _open_operations(app.config.get("HUB_STAFF_OPEN_OPERATIONS") or "[]", operations)
    open_use = _OpenUseLog()
    slack_secret = app.config.get("SLACK_SIGNING_SECRET")
    slack_signatures = SignatureVerifier(slack_secret) if slack_secret else None

    @app.before_request
    def require_staff_access():
        endpoint = request.endpoint or ""
        if endpoint == "health.health" or endpoint.startswith("staff_auth.") or _browser_public_path():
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

        operation = _operation_name(endpoint)
        credentials = request.authorization
        if credentials and credentials.type == "bearer":
            if any(operation in allowed and _matches(credentials.token, key) for key, allowed in grants):
                return None

        email = _session_email()
        if email:
            if request.method not in SAFE_METHODS and not _same_origin():
                return _error("Staff writes require a same-origin request", 403)
            g.hub_staff_email = email
            return None

        if operation in open_operations:
            open_use.record(operation)
            g.hub_open_operation = True
            return None
        if not _password_configured():
            return _error("Staff access unavailable", 503)
        if endpoint == "serve_frontend" and request.method in SAFE_METHODS:
            return _sign_in_redirect()
        return _error("Sign in required", 401, sign_in=True)

    @app.after_request
    def redact_open_operation(response):
        if getattr(g, "hub_open_operation", False) and response.is_json and not response.is_streamed:
            data = response.get_json(silent=True)
            if data is not None:
                response.set_data(json.dumps(_redact(data)))
        return response

    @app.after_request
    def prevent_staff_caching(response):
        if getattr(g, "hub_staff_protected", False):
            response.headers["Cache-Control"] = "no-store"
        return response
