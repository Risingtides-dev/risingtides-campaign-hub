"""Per-source operator login limiter; calls _check_operator_login directly."""
from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event, local

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import sessionmaker

from campaign_manager import db as _db
from campaign_manager.blueprints.sound_assignments import (
    _check_operator_login,
    _operator_source_key,
    _MAX_OPERATOR_LOGIN_SOURCES,
)
from campaign_manager.models import SoundOperatorLoginState

_CORRECT = "correct-operator-password-0123456789"


@pytest.fixture(autouse=True)
def configure(monkeypatch):
    monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", _CORRECT)


def _call(app, password, remote_addr="127.0.0.1"):
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": remote_addr}):
        return _check_operator_login(password)


# ── SQLite-backed tests (run on every CI pass) ─────────────────────────────


def test_shared_lockout_and_recovery(app, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1000)
    for _ in range(9):
        assert _call(app, "wrong") == "invalid"
    assert _call(app, "wrong") == "limited"
    assert _call(app, _CORRECT) == "limited"
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1299)
    assert _call(app, _CORRECT) == "limited"
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1301)
    assert _call(app, _CORRECT) == "ok"


def test_hostile_source_does_not_lock_another_source(app, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1000)
    for _ in range(10):
        _call(app, "wrong", remote_addr="198.51.100.10")
    assert _call(app, _CORRECT, remote_addr="198.51.100.10") == "limited"
    assert _call(app, _CORRECT, remote_addr="203.0.113.20") == "ok"


def test_spoofed_forwarded_for_prefix_ignored(app, monkeypatch):
    app.config["TESTING"] = False
    monkeypatch.setenv("SOUND_OPERATOR_TRUSTED_PROXY_CIDRS", "10.0.0.0/24")
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.5"},
                                   headers={"X-Forwarded-For": "198.51.100.9, 203.0.113.20"}):
        source = _operator_source_key()
    assert source is not None
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.5"},
                                   headers={"X-Forwarded-For": "192.0.2.99, 203.0.113.20"}):
        assert _operator_source_key() == source
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.6"},
                                   headers={"X-Forwarded-For": "203.0.113.21"}):
        assert _operator_source_key() != source
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "198.51.100.9"},
                                   headers={"X-Forwarded-For": "203.0.113.20"}):
        assert _operator_source_key() is None
    app.config["TESTING"] = True


def test_unverified_proxy_returns_unavailable(app, monkeypatch):
    app.config["TESTING"] = False
    monkeypatch.delenv("SOUND_OPERATOR_TRUSTED_PROXY_CIDRS", raising=False)
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.5"},
                                   headers={"X-Forwarded-For": "203.0.113.20"}):
        assert _operator_source_key() is None
        assert _check_operator_login(_CORRECT) == "unavailable"
    app.config["TESTING"] = True


def test_cap_blocks_new_sources_without_blocking_known_source(app, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments._MAX_OPERATOR_LOGIN_SOURCES", 2)
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1000)
    assert _call(app, "wrong", "198.51.100.10") == "invalid"
    assert _call(app, "wrong", "198.51.100.11") == "invalid"
    # Cap full: a new unknown source is blocked even with correct password
    assert _call(app, "wrong", "198.51.100.12") == "limited"
    assert _call(app, _CORRECT, "198.51.100.12") == "ok"
    # An existing source with failure state can still authenticate correctly
    assert _call(app, _CORRECT, "198.51.100.10") == "ok"


# ── PostgreSQL concurrency tests (skipped without TEST_POSTGRES_DATABASE_URL) ─


@pytest.fixture
def postgres_login_state(app, monkeypatch):
    url = os.environ.get("TEST_POSTGRES_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_POSTGRES_DATABASE_URL for PostgreSQL login concurrency")

    schema = f"sound_operator_{uuid.uuid4().hex[:16]}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, pool_size=4, max_overflow=0)

    @event.listens_for(engine, "checkout")
    def set_search_path(connection, _record, _proxy):
        cursor = connection.cursor()
        cursor.execute(f'SET search_path TO "{schema}"')
        cursor.close()

    old_engine, old_session = _db._engine, _db._SessionLocal
    try:
        SoundOperatorLoginState.__table__.create(engine, checkfirst=True)
        _db._engine = engine
        _db._SessionLocal = sessionmaker(bind=engine)
        monkeypatch.setenv("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", _CORRECT)
        yield engine
    finally:
        _db._engine, _db._SessionLocal = old_engine, old_session
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_concurrent_workers_share_limit_without_lost_attempts(app, postgres_login_state, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1000)

    def attempt(password="wrong", source="198.51.100.10"):
        return _call(app, password, remote_addr=source)

    for _ in range(8):
        assert attempt() == "invalid"

    role = local()
    first_has_lock = Event()
    second_select_started = Event()
    release_first = Event()

    def is_lock_select(statement):
        return "sound_operator_login_state" in statement and "FOR UPDATE" in statement.upper()

    def before_execute(_conn, _cursor, statement, _params, _context, _many):
        if getattr(role, "name", None) == "second" and is_lock_select(statement):
            second_select_started.set()

    def after_execute(_conn, _cursor, statement, _params, _context, _many):
        if getattr(role, "name", None) == "first" and is_lock_select(statement):
            first_has_lock.set()
            if not release_first.wait(timeout=10):
                raise AssertionError("first lock was not released")

    event.listen(postgres_login_state, "before_cursor_execute", before_execute)
    event.listen(postgres_login_state, "after_cursor_execute", after_execute)
    try:
        def worker(name):
            role.name = name
            return attempt()

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(worker, "first")
            try:
                assert first_has_lock.wait(timeout=10), "first worker never acquired row lock"
                second = workers.submit(worker, "second")
                assert second_select_started.wait(timeout=10), "second worker never reached locked row"
                with pytest.raises(FutureTimeout):
                    second.result(timeout=0.3)
            finally:
                release_first.set()
            assert first.result(timeout=10) == "invalid"
            assert second.result(timeout=10) == "limited"
    finally:
        event.remove(postgres_login_state, "before_cursor_execute", before_execute)
        event.remove(postgres_login_state, "after_cursor_execute", after_execute)

    with postgres_login_state.connect() as conn:
        assert conn.execute(text("SELECT max(failed_count) FROM sound_operator_login_state")).scalar_one() == 10
    assert attempt(_CORRECT) == "limited"
    assert attempt(_CORRECT, source="203.0.113.20") == "ok"

    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1301)
    assert attempt(_CORRECT) == "ok"


def test_distinct_sources_cannot_race_past_storage_cap(app, postgres_login_state, monkeypatch):
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments._MAX_OPERATOR_LOGIN_SOURCES", 1)
    monkeypatch.setattr("campaign_manager.blueprints.sound_assignments.time.time", lambda: 1000)
    first_has_lock = Event()
    release_first = Event()
    role = local()

    def after_execute(_conn, _cursor, statement, _params, _context, _many):
        if (getattr(role, "name", None) == "first"
                and "pg_try_advisory_xact_lock" in statement and "key" in statement):
            first_has_lock.set()
            if not release_first.wait(timeout=10):
                raise AssertionError("allocation lock was not released")

    def attempt(name, source):
        role.name = name
        return _call(app, "wrong", remote_addr=source)

    event.listen(postgres_login_state, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(attempt, "first", "198.51.100.10")
            try:
                assert first_has_lock.wait(timeout=10)
                second = workers.submit(attempt, "second", "198.51.100.11")
                assert second.result(timeout=2) == "limited"
            finally:
                release_first.set()
            assert first.result(timeout=10) == "invalid"
    finally:
        event.remove(postgres_login_state, "after_cursor_execute", after_execute)

    with postgres_login_state.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM sound_operator_login_state")).scalar_one() == 1
