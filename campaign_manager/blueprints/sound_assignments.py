"""Sound Assignments proxy.

Thin pass-through to the Content Posting Lab's Telegram + Roster + Sounds
APIs. The lab is the source of truth for Telegram state (posters, pages,
sounds, page playlists). Campaign Hub provides the user-facing UI on top.

Single-origin frontend → no CORS, no exposing the lab URL in the bundle.

Access model:
  - Service callers: X-Hub-Write-Key matching HUB_WRITE_KEY bypasses the
    operator session for all routes except /login and /session.
  - Browser callers: authenticated operator session with CSRF token.
  - HUB_WRITE_KEY must always be set; missing config returns 503.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
import time
from urllib.parse import urlencode, urlsplit

import requests
from flask import Blueprint, current_app, jsonify, request, session
from sqlalchemy import func, select, text

from campaign_manager import db
from campaign_manager.models import SoundOperatorLoginState

sound_assignments_bp = Blueprint("sound_assignments", __name__, url_prefix="/api/sound-assignments")

_MAX_OPERATOR_LOGIN_SOURCES = 10_000
_OPERATOR_SOURCE_INSERT_LOCK = 0x6F70657261746F72


def _operator_password() -> str:
    configured = os.environ.get("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD")
    if configured is None:
        configured = current_app.config.get("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD")
    return (configured or "").strip()


def _operator_source_key() -> str | None:
    """Use only the socket peer or a forwarded chain from a verified edge."""
    try:
        peer = ipaddress.ip_address(request.remote_addr or "")
        if current_app.config.get("TESTING"):
            client = peer
        else:
            configured = (os.environ.get("SOUND_OPERATOR_TRUSTED_PROXY_CIDRS") or "").strip()
            if not configured:
                return None
            trusted = [ipaddress.ip_network(value.strip(), strict=False)
                       for value in configured.split(",") if value.strip()]
            if not trusted or not any(peer in network for network in trusted):
                return None
            chain = [ipaddress.ip_address(value.strip())
                     for value in request.headers.get("X-Forwarded-For", "").split(",") if value.strip()]
            if not chain or len(chain) > 16:
                return None
            client = next((address for address in reversed(chain)
                           if not any(address in network for network in trusted)), None)
            if client is None:
                return None
        secret = current_app.secret_key
        if not isinstance(secret, str) or not secret.strip():
            return None
        return hmac.new(secret.encode(), client.packed, hashlib.sha256).hexdigest()
    except ValueError:
        return None


def _check_operator_login(password: str) -> str:
    """Serialize attempts in PostgreSQL so all workers share one bounded lockout."""
    if db._SessionLocal is None or (
        getattr(getattr(db._engine, "dialect", None), "name", "") != "postgresql"
        and not current_app.config.get("TESTING")
    ):
        return "unavailable"
    source_key = _operator_source_key()
    if source_key is None:
        return "unavailable"
    now = int(time.time())
    try:
        with db._SessionLocal.begin() as transaction:
            state = transaction.get(SoundOperatorLoginState, source_key, with_for_update=True)
            if state is None:
                if db._engine.dialect.name == "postgresql":
                    source_lock = int(source_key[:16], 16) & ((1 << 63) - 1)
                    if source_lock == _OPERATOR_SOURCE_INSERT_LOCK:
                        source_lock ^= 1
                    locked = transaction.scalar(text(
                        "SELECT pg_try_advisory_xact_lock(:source)"
                    ), {"source": source_lock})
                    if not locked:
                        return "limited"
                state = transaction.get(SoundOperatorLoginState, source_key, with_for_update=True)
                if state is None:
                    if hmac.compare_digest(password, _operator_password()):
                        return "ok"
                    if db._engine.dialect.name == "postgresql":
                        locked = transaction.scalar(text(
                            "SELECT pg_try_advisory_xact_lock(:key)"
                        ), {"key": _OPERATOR_SOURCE_INSERT_LOCK})
                        if not locked:
                            return "limited"
                    count = transaction.scalar(select(func.count()).select_from(SoundOperatorLoginState))
                    if count >= _MAX_OPERATOR_LOGIN_SOURCES:
                        return "limited"
                    state = SoundOperatorLoginState(source_key=source_key, window_started_at=now,
                                                    failed_count=0, locked_until=0)
                    transaction.add(state)
                    transaction.flush()
            if state.locked_until > now:
                return "limited"
            if now - state.window_started_at >= 300:
                state.window_started_at = now
                state.failed_count = 0
            if hmac.compare_digest(password, _operator_password()):
                state.failed_count = 0
                state.locked_until = 0
                return "ok"
            state.failed_count += 1
            if state.failed_count >= 10:
                state.locked_until = now + 300
                return "limited"
            return "invalid"
    except Exception:
        return "unavailable"


def prune_sound_operator_login_state(*, now: int | None = None, max_seconds: float = 10.0) -> int:
    """Scheduled, time-bounded cleanup of inactive source rows. Never runs on login."""
    if db._SessionLocal is None or getattr(getattr(db._engine, "dialect", None), "name", "") != "postgresql":
        return 0
    current = int(time.time()) if now is None else now
    cutoff = current - 86400
    deadline = time.monotonic() + max_seconds
    removed = 0
    # Lock candidates before deleting so a concurrent login cannot refresh a
    # selected row between its age check and deletion. Skip active row locks.
    statement = text("""
        DELETE FROM sound_operator_login_state
        WHERE source_key IN (
            SELECT source_key FROM sound_operator_login_state
            WHERE window_started_at < :cutoff AND locked_until <= :now
            ORDER BY window_started_at, source_key
            LIMIT 500 FOR UPDATE SKIP LOCKED
        )
    """)
    with db._SessionLocal.begin() as transaction:
        # The table is created at startup; before that (or if it was never
        # created) cleanup is a silent no-op rather than an UndefinedTable error.
        if transaction.scalar(text("SELECT to_regclass('sound_operator_login_state')")) is None:
            return 0
    while time.monotonic() < deadline:
        with db._SessionLocal.begin() as transaction:
            count = transaction.execute(statement, {"cutoff": cutoff, "now": current}).rowcount
        removed += count
        if count < 500:
            break
    return removed


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _same_origin() -> bool:
    """True when the request is same-origin (browser fetch safety check)."""
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlsplit(origin)
        expected_scheme = "https" if current_app.config.get("IS_RAILWAY") else request.scheme
        return (
            parsed.scheme == expected_scheme
            and parsed.netloc == request.host
            and not parsed.path.rstrip("/")
        )
    return request.headers.get("Sec-Fetch-Site") == "same-origin"


@sound_assignments_bp.before_request
def _require_operator_or_server_key():
    """Gate: HUB_WRITE_KEY required; service key or operator session grants access."""
    write_key = (current_app.config.get("HUB_WRITE_KEY") or "").strip()
    if not write_key:
        return jsonify({"error": "Sound Assignments is not configured."}), 503

    # Service-to-server callers: existing explicit-key contract, no session needed.
    # Excluded from /login and /session so those endpoints stay operator-only.
    supplied = request.headers.get("X-Hub-Write-Key", "")
    if (
        request.endpoint not in {"sound_assignments.login", "sound_assignments.operator_session"}
        and supplied
        and hmac.compare_digest(supplied, write_key)
    ):
        return None

    # Browser path: verify operator config is complete before accepting any request.
    pw = _operator_password()
    secret_ok = current_app.config.get("TESTING") or bool(
        (os.environ.get("SECRET_KEY") or "").strip()
    )
    if (
        len(pw) < 32
        or hmac.compare_digest(write_key, pw)
        or not secret_ok
        or not current_app.config.get("CONTENT_LAB_HUB_API_KEY")
    ):
        return jsonify({"error": "Sound Assignments operator access is not configured."}), 503

    # /login and /session handle their own auth; just enforce same-origin on mutations.
    if request.endpoint in {"sound_assignments.login", "sound_assignments.operator_session"}:
        if request.method not in _SAFE_METHODS and not _same_origin():
            return jsonify({"error": "Cross-origin request refused."}), 403
        return None

    # All other routes require an authenticated operator session.
    if not session.get("sound_operator") or not session.get("sound_csrf"):
        return jsonify({"error": "Operator login required."}), 401

    # Non-safe mutations additionally require a same-origin CSRF token.
    if request.method not in _SAFE_METHODS:
        token = session.get("sound_csrf", "")
        if not _same_origin() or not hmac.compare_digest(
            request.headers.get("X-CSRF-Token", ""), token
        ):
            return jsonify({"error": "CSRF validation failed."}), 403


# ── Operator session management ────────────────────────────────────────────


@sound_assignments_bp.post("/login")
def login():
    """Authenticate an operator. Same-origin enforced by before_request."""
    body = request.get_json(silent=True) or {}
    result = _check_operator_login(body.get("password", ""))
    if result == "unavailable":
        return jsonify({"error": "Login unavailable."}), 503
    if result == "limited":
        return jsonify({"error": "Too many attempts."}), 429
    if result != "ok":
        return jsonify({"error": "Invalid password."}), 401
    session.clear()
    session.permanent = True
    csrf_token = secrets.token_urlsafe(32)
    session["sound_operator"] = True
    session["sound_csrf"] = csrf_token
    return jsonify({"authenticated": True, "csrf_token": csrf_token})


@sound_assignments_bp.get("/session")
def operator_session():
    """Return the current operator session status.

    A live session returns its CSRF token too: the token lives only in the
    HttpOnly cookie and the page's memory, so a reload or a new tab must be
    able to resume the valid session without asking for the password again.
    """
    token = session.get("sound_csrf", "")
    authenticated = bool(session.get("sound_operator") and token)
    payload = {"authenticated": authenticated}
    if authenticated:
        payload["csrf_token"] = token
    # Per-session GET body that carries the token: keep it out of shared caches.
    return jsonify(payload), 200, {"Cache-Control": "no-store"}


@sound_assignments_bp.post("/logout")
def logout():
    """Terminate the operator session. Requires a live session and CSRF token."""
    session.clear()
    return jsonify({"authenticated": False})


# ── Proxy helpers ──────────────────────────────────────────────────────────


def _lab_url(path: str, query: dict | None = None) -> str:
    base = current_app.config["CONTENT_LAB_URL"]
    url = f"{base}{path}"
    if query:
        url = f"{url}?{urlencode(query)}"
    return url


def _proxy(method: str, path: str, *, json_body=None, query=None, timeout=30):
    """Forward an HTTP call to the lab. Always returns a (Flask response, status) tuple."""
    url = _lab_url(path, query=query)
    api_key = current_app.config.get("CONTENT_LAB_HUB_API_KEY")
    options = {"json": json_body, "timeout": timeout}
    if api_key:
        options["headers"] = {"X-API-Key": api_key}
        options["allow_redirects"] = False
    try:
        resp = requests.request(method, url, **options)
    except requests.RequestException as exc:
        # Invalid-header errors may contain the configured credential.
        detail = "Content Lab request failed" if api_key else str(exc)
        return jsonify({"error": "lab_unreachable", "detail": detail}), 502

    content_type = resp.headers.get("Content-Type", "")
    if "application/json" in content_type:
        try:
            return jsonify(resp.json()), resp.status_code
        except ValueError:
            pass

    # Non-JSON or unparseable JSON — wrap text in an error envelope so the
    # frontend always gets JSON back from this proxy.
    return jsonify({"error": "non_json_response", "body": resp.text[:500]}), resp.status_code


# ── Read endpoints (loaded by the UI on mount) ─────────────────────────────


@sound_assignments_bp.get("/posters")
def get_posters():
    """List all posters with their page assignments."""
    return _proxy("GET", "/api/telegram/posters")


@sound_assignments_bp.get("/pages")
def get_pages():
    """List all roster pages."""
    return _proxy("GET", "/api/roster/")


@sound_assignments_bp.get("/sounds")
def get_sounds():
    """List sounds. Pass active_only=false in query string to include inactive."""
    active_only = request.args.get("active_only", "true")
    return _proxy("GET", "/api/telegram/sounds", query={"active_only": active_only})


@sound_assignments_bp.get("/playlists")
def get_all_playlists():
    """All page playlists in one shot — {integration_id: [sound_id, ...]}."""
    return _proxy("GET", "/api/telegram/playlists")


@sound_assignments_bp.get("/pages/<integration_id>/playlist")
def get_page_playlist(integration_id):
    """Single page playlist with full sound details."""
    return _proxy("GET", f"/api/telegram/pages/{integration_id}/playlist")


@sound_assignments_bp.get("/posters/<poster_id>/preview")
def preview_poster(poster_id):
    """Preview the message a poster would receive — no send."""
    return _proxy("GET", f"/api/telegram/posters/{poster_id}/preview")


@sound_assignments_bp.get("/status")
def get_status():
    """Telegram integration health (bot running, sound counts, etc)."""
    return _proxy("GET", "/api/telegram/status")


# ── Write endpoints (playlist edits) ───────────────────────────────────────


@sound_assignments_bp.put("/pages/<integration_id>/playlist")
def replace_playlist(integration_id):
    """Replace a page's playlist wholesale. Body: {sound_ids: [...]}."""
    return _proxy("PUT", f"/api/telegram/pages/{integration_id}/playlist", json_body=request.get_json())


@sound_assignments_bp.post("/pages/<integration_id>/playlist/songs")
def add_song(integration_id):
    """Append a sound to a page's playlist. Body: {sound_id: '...'}."""
    return _proxy("POST", f"/api/telegram/pages/{integration_id}/playlist/songs", json_body=request.get_json())


@sound_assignments_bp.delete("/pages/<integration_id>/playlist/songs/<sound_id>")
def remove_song(integration_id, sound_id):
    """Remove a sound from a page's playlist."""
    return _proxy("DELETE", f"/api/telegram/pages/{integration_id}/playlist/songs/{sound_id}")


@sound_assignments_bp.delete("/pages/<integration_id>/playlist")
def clear_playlist(integration_id):
    """Wipe a page's playlist entirely."""
    return _proxy("DELETE", f"/api/telegram/pages/{integration_id}/playlist")


# ── Sync + Send ────────────────────────────────────────────────────────────


@sound_assignments_bp.post("/sync")
def sync_sounds():
    """Refresh the sound pool from Hub (active campaigns) + Notion (sound URLs).

    Returns the lab's sync result, including the unmatched-campaigns list which
    the UI surfaces as a warning panel.
    """
    return _proxy("POST", "/api/telegram/sounds/sync", timeout=60)


@sound_assignments_bp.post("/send/<poster_id>")
def send_to_poster(poster_id):
    """Send the personalized daily message to one poster's Sounds topic."""
    return _proxy("POST", f"/api/telegram/sound-assignments/send/{poster_id}", timeout=60)


@sound_assignments_bp.post("/send-all")
def send_to_all():
    """Send personalized daily messages to every poster."""
    return _proxy("POST", "/api/telegram/sound-assignments/send-all", timeout=120)
