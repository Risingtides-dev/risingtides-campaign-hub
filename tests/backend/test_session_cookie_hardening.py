"""Session cookie attribute hardening (issue #453)."""
from __future__ import annotations

import pytest

from campaign_manager import create_app


def _base_config(**overrides):
    return {"DATABASE_URL": "", "SCHEDULER_ENABLED": False, **overrides}


@pytest.fixture
def _app_testing():
    return create_app(_base_config(TESTING=True))


@pytest.fixture
def _app_non_testing():
    return create_app(_base_config(TESTING=False, DEBUG=False, IS_RAILWAY=False))


@pytest.fixture
def _app_railway():
    return create_app(_base_config(TESTING=False, DEBUG=False, IS_RAILWAY=True))


def test_httponly_and_samesite_flags_always_set(_app_testing):
    assert _app_testing.config["SESSION_COOKIE_HTTPONLY"] is True
    assert _app_testing.config["SESSION_COOKIE_SAMESITE"] == "Strict"


def test_secure_off_in_testing(_app_testing):
    assert _app_testing.config["SESSION_COOKIE_SECURE"] is False


def test_secure_on_outside_testing(_app_non_testing):
    assert _app_non_testing.config["SESSION_COOKIE_SECURE"] is True


def test_secure_on_railway(_app_railway):
    assert _app_railway.config["SESSION_COOKIE_SECURE"] is True


def test_permanent_session_lifetime_is_30_minutes(_app_testing):
    from datetime import timedelta
    assert _app_testing.config["PERMANENT_SESSION_LIFETIME"] == timedelta(minutes=30)
