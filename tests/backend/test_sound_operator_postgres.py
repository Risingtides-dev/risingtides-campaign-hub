"""Disposable PostgreSQL coverage for the sound operator login janitor.

Set TEST_POSTGRES_DATABASE_URL to a disposable database. Every run creates and
removes its own schema; it never writes into the URL's default schema.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import uuid

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from campaign_manager import db
from campaign_manager.models import SoundOperatorLoginState
from campaign_manager.blueprints.sound_assignments import prune_sound_operator_login_state


def test_login_janitor_leaves_sqlite_state_untouched(app):
    with db._SessionLocal.begin() as transaction:
        transaction.add(SoundOperatorLoginState(
            source_key="stale", window_started_at=1, failed_count=1, locked_until=0,
        ))

    assert prune_sound_operator_login_state(now=100_000) == 0

    with db._SessionLocal.begin() as transaction:
        assert transaction.get(SoundOperatorLoginState, "stale") is not None


@pytest.fixture
def postgres_login_state(monkeypatch):
    url = os.environ.get("TEST_POSTGRES_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_POSTGRES_DATABASE_URL for PostgreSQL login janitor tests")

    schema = f"sound_operator_{uuid.uuid4().hex[:16]}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, pool_size=4, max_overflow=0)

    @event.listens_for(engine, "checkout")
    def set_test_search_path(connection, _record, _proxy):
        cursor = connection.cursor()
        cursor.execute(f'SET search_path TO "{schema}"')
        cursor.close()

    old_engine, old_session = db._engine, db._SessionLocal
    try:
        SoundOperatorLoginState.__table__.create(engine, checkfirst=True)
        db._engine = engine
        db._SessionLocal = sessionmaker(bind=engine)
        yield engine
    finally:
        db._engine, db._SessionLocal = old_engine, old_session
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_login_janitor_prunes_only_inactive_rows_in_bounded_batches(postgres_login_state):
    now = 100_000
    with db._SessionLocal.begin() as transaction:
        transaction.add_all([
            SoundOperatorLoginState(source_key=f"stale-{i:04}", window_started_at=now - 90_000,
                                    failed_count=1, locked_until=0)
            for i in range(501)
        ])
        transaction.add_all([
            SoundOperatorLoginState(source_key="recent", window_started_at=now - 60,
                                    failed_count=1, locked_until=0),
            SoundOperatorLoginState(source_key="active-lock", window_started_at=now - 90_000,
                                    failed_count=10, locked_until=now + 60),
        ])
    assert prune_sound_operator_login_state(now=now) == 501
    with db._SessionLocal.begin() as transaction:
        assert {row.source_key for row in transaction.query(SoundOperatorLoginState).all()} == {
            "recent", "active-lock"
        }
    assert prune_sound_operator_login_state(now=now + 61) == 1
    assert prune_sound_operator_login_state(now=now + 86_400) == 1


def test_login_janitor_skips_row_locked_by_another_worker(postgres_login_state):
    now = 100_000
    with db._SessionLocal.begin() as transaction:
        transaction.add(SoundOperatorLoginState(source_key="locked-by-login",
                                                window_started_at=now - 90_000,
                                                failed_count=1, locked_until=0))
        transaction.add(SoundOperatorLoginState(source_key="free-stale",
                                                window_started_at=now - 90_000,
                                                failed_count=1, locked_until=0))
    with db._SessionLocal.begin() as login_transaction:
        state = login_transaction.get(SoundOperatorLoginState, "locked-by-login", with_for_update=True)
        assert state is not None
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(prune_sound_operator_login_state, now=now)
            assert future.result(timeout=5) == 1
        # A concurrent login refresh remains safe while cleanup skips its row.
        state.window_started_at = now
        state.failed_count += 1
    with db._SessionLocal.begin() as transaction:
        assert transaction.get(SoundOperatorLoginState, "locked-by-login").failed_count == 2
        assert transaction.get(SoundOperatorLoginState, "free-stale") is None
    assert prune_sound_operator_login_state(now=now) == 0


def test_login_janitor_returns_zero_when_postgres_table_is_absent(monkeypatch):
    statements = []

    class FakeTransaction:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def scalar(self, statement):
            statements.append(str(statement))
            return None

        def execute(self, statement, params=None):  # pragma: no cover - must not run
            raise AssertionError("DELETE must not run when the table is absent")

    class FakeSessionFactory:
        def begin(self):
            return FakeTransaction()

    class FakeEngine:
        dialect = type("Dialect", (), {"name": "postgresql"})()

    monkeypatch.setattr(db, "_engine", FakeEngine())
    monkeypatch.setattr(db, "_SessionLocal", FakeSessionFactory())
    assert prune_sound_operator_login_state(now=100_000) == 0
    assert statements == ["SELECT to_regclass('sound_operator_login_state')"]


def test_login_janitor_returns_zero_when_postgres_table_was_dropped(postgres_login_state):
    SoundOperatorLoginState.__table__.drop(postgres_login_state)
    assert prune_sound_operator_login_state(now=100_000) == 0
