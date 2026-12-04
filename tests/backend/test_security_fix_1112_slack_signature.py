"""Tests for Slack v0 signature verification on /api/webhooks/slack/events.

Covers:
- Valid signature → 200 (or 503 when Bolt not configured, not 401)
- Wrong signature → 401
- Missing headers → 401
- Stale timestamp (> 300 s old) → 401
- Future timestamp (> 300 s ahead) → 401
- Oversized numeric timestamp (> 12 digits) → 401
- Empty / unset SLACK_SIGNING_SECRET → 503
- URL-verification challenge not echoed unless signature passes
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time

import pytest


SECRET = "test_signing_secret_abc123"


def _make_sig(secret: str, ts: str, body: bytes) -> str:
    base = b"v0:" + ts.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def _post(client, body_dict, *, ts=None, sig=None, secret=SECRET, env_secret=SECRET):
    body_bytes = json.dumps(body_dict).encode()
    ts_str = ts if ts is not None else str(int(time.time()))
    sig_str = sig if sig is not None else _make_sig(secret, ts_str, body_bytes)
    headers = {
        "Content-Type": "application/json",
        "X-Slack-Request-Timestamp": ts_str,
        "X-Slack-Signature": sig_str,
    }
    old = os.environ.get("SLACK_SIGNING_SECRET")
    if env_secret is not None:
        os.environ["SLACK_SIGNING_SECRET"] = env_secret
    else:
        os.environ.pop("SLACK_SIGNING_SECRET", None)
    try:
        return client.post("/api/webhooks/slack/events", data=body_bytes, headers=headers)
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old


# ---------------------------------------------------------------------------
# Valid signature — must NOT be 401 (503 is acceptable when Bolt not wired)
# ---------------------------------------------------------------------------

def test_valid_signature_not_rejected(client):
    resp = _post(client, {"type": "event_callback", "event": {}})
    assert resp.status_code != 401
    assert resp.status_code != 503 or resp.get_json().get("error") != "Invalid Slack signature"


def test_valid_signature_challenge_echoed(client):
    body = {"type": "url_verification", "challenge": "abc123challenge"}
    resp = _post(client, body)
    # 401 would mean signature rejected — challenge must NOT be blocked by sig check
    assert resp.status_code == 200
    assert resp.get_json()["challenge"] == "abc123challenge"


# ---------------------------------------------------------------------------
# Wrong signature
# ---------------------------------------------------------------------------

def test_wrong_signature_returns_401(client):
    body_bytes = b'{"type":"event_callback"}'
    ts = str(int(time.time()))
    bad_sig = "v0=" + "a" * 64
    headers = {
        "Content-Type": "application/json",
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": bad_sig,
    }
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post("/api/webhooks/slack/events", data=body_bytes, headers=headers)
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401
    assert resp.get_json()["error"] == "Invalid Slack signature"


def test_tampered_body_returns_401(client):
    ts = str(int(time.time()))
    real_body = b'{"type":"event_callback"}'
    good_sig = _make_sig(SECRET, ts, real_body)
    # send a different body
    headers = {
        "Content-Type": "application/json",
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": good_sig,
    }
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post(
            "/api/webhooks/slack/events",
            data=b'{"type":"tampered"}',
            headers=headers,
        )
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Missing headers
# ---------------------------------------------------------------------------

def test_missing_timestamp_header_returns_401(client):
    body_bytes = b'{"type":"event_callback"}'
    ts = str(int(time.time()))
    sig = _make_sig(SECRET, ts, body_bytes)
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post(
            "/api/webhooks/slack/events",
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Slack-Signature": sig,
                # no X-Slack-Request-Timestamp
            },
        )
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401


def test_missing_signature_header_returns_401(client):
    body_bytes = b'{"type":"event_callback"}'
    ts = str(int(time.time()))
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post(
            "/api/webhooks/slack/events",
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Slack-Request-Timestamp": ts,
                # no X-Slack-Signature
            },
        )
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401


def test_missing_both_headers_returns_401(client):
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post(
            "/api/webhooks/slack/events",
            data=b'{}',
            headers={"Content-Type": "application/json"},
        )
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Timestamp staleness
# ---------------------------------------------------------------------------

def test_stale_timestamp_returns_401(client):
    stale_ts = str(int(time.time()) - 301)
    resp = _post(client, {"type": "event_callback"}, ts=stale_ts, secret=SECRET)
    # Sig was computed with the stale ts, so it's correctly formed but old
    assert resp.status_code == 401
    assert resp.get_json()["error"] == "Invalid Slack signature"


def test_future_timestamp_returns_401(client):
    future_ts = str(int(time.time()) + 301)
    resp = _post(client, {"type": "event_callback"}, ts=future_ts, secret=SECRET)
    assert resp.status_code == 401



# ---------------------------------------------------------------------------
# Oversized numeric timestamp (> 12 digits)
# ---------------------------------------------------------------------------

def test_oversized_timestamp_returns_401(client):
    big_ts = "9" * 13  # 13 digits — rejected by regex
    resp = _post(client, {"type": "event_callback"}, ts=big_ts, secret=SECRET)
    assert resp.status_code == 401


def test_non_numeric_timestamp_returns_401(client):
    resp = _post(client, {"type": "event_callback"}, ts="not-a-number", secret=SECRET)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Empty / unset SLACK_SIGNING_SECRET → 503
# ---------------------------------------------------------------------------

def test_unset_secret_returns_503(client):
    resp = _post(client, {"type": "event_callback"}, env_secret=None)
    assert resp.status_code == 503
    assert resp.get_json()["error"] == "Slack signing unavailable"


def test_empty_string_secret_returns_503(client):
    resp = _post(client, {"type": "event_callback"}, env_secret="")
    assert resp.status_code == 503
    assert resp.get_json()["error"] == "Slack signing unavailable"


# ---------------------------------------------------------------------------
# Challenge must NOT be echoed without a valid signature
# ---------------------------------------------------------------------------

def test_challenge_not_echoed_with_wrong_signature(client):
    body = {"type": "url_verification", "challenge": "shouldnotappear"}
    body_bytes = json.dumps(body).encode()
    ts = str(int(time.time()))
    bad_sig = "v0=" + "b" * 64
    old = os.environ.get("SLACK_SIGNING_SECRET")
    os.environ["SLACK_SIGNING_SECRET"] = SECRET
    try:
        resp = client.post(
            "/api/webhooks/slack/events",
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Slack-Request-Timestamp": ts,
                "X-Slack-Signature": bad_sig,
            },
        )
    finally:
        if old is None:
            os.environ.pop("SLACK_SIGNING_SECRET", None)
        else:
            os.environ["SLACK_SIGNING_SECRET"] = old
    assert resp.status_code == 401
    data = resp.get_json()
    assert "shouldnotappear" not in str(data)


def test_challenge_not_echoed_with_missing_secret(client):
    resp = _post(
        client,
        {"type": "url_verification", "challenge": "nope"},
        env_secret=None,
    )
    assert resp.status_code == 503
    assert "nope" not in str(resp.get_json())
