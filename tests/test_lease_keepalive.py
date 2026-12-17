"""The scrape lock session must survive a long external step (12-17 live failure:
"scrape job lock connection lost" after ~9.5 idle minutes behind a proxy)."""
import threading
import time

import pytest

from campaign_manager import db


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _IdleDroppingConnection:
    """Like a proxied Postgres session: dies if nothing is sent for `idle` seconds."""

    def __init__(self, idle):
        self.idle, self.last, self.dead = idle, time.monotonic(), False
        self.threads = set()

    def execute(self, statement, params=None):
        self.threads.add(threading.current_thread().name)
        now = time.monotonic()
        if self.dead or now - self.last > self.idle:
            self.dead = True
            raise ConnectionError("server closed the connection unexpectedly")
        self.last = now
        sql = str(statement)
        if "pg_backend_pid" in sql:
            return _Result(42)
        return _Result(True)

    def commit(self):
        pass


def test_lock_survives_a_step_longer_than_the_proxy_idle_limit():
    conn = _IdleDroppingConnection(idle=0.3)
    lease = db._ScrapeJobLease(conn, 42, key=7, heartbeat_secs=0.05)
    try:
        time.sleep(1.0)  # the long external scrape
        lease.assert_held()
    finally:
        lease.stop()
    assert "scrape-lease-heartbeat" in conn.threads


def test_without_a_heartbeat_the_same_step_loses_the_lock():
    conn = _IdleDroppingConnection(idle=0.3)
    lease = db._ScrapeJobLease(conn, 42, key=7, heartbeat_secs=3600)
    try:
        time.sleep(0.5)
        with pytest.raises(db.ScrapeJobLockLost, match="connection lost"):
            lease.assert_held()
    finally:
        lease.stop()


def test_a_dead_connection_is_still_reported_as_lock_loss():
    conn = _IdleDroppingConnection(idle=0.3)
    conn.dead = True
    lease = db._ScrapeJobLease(conn, 42, key=7, heartbeat_secs=0.02)
    try:
        time.sleep(0.2)
        with pytest.raises(db.ScrapeJobLockLost, match="connection lost"):
            lease.assert_held()
    finally:
        lease.stop()


def test_one_heartbeat_hiccup_does_not_end_the_lease():
    conn = _IdleDroppingConnection(idle=5)
    real = conn.execute
    calls = {"n": 0}

    def flaky(statement, params=None):
        if "SELECT 1" == str(statement) and calls["n"] == 0:
            calls["n"] += 1
            raise ConnectionError("statement timeout")
        return real(statement, params)

    conn.execute = flaky
    lease = db._ScrapeJobLease(conn, 42, key=7, heartbeat_secs=0.02)
    try:
        time.sleep(0.2)
        lease.assert_held()
    finally:
        lease.stop()
    assert calls["n"] == 1


def test_a_stuck_heartbeat_never_shares_the_connection(monkeypatch):
    release = threading.Event()

    class Stuck(_IdleDroppingConnection):
        def execute(self, statement, params=None):
            if str(statement) == "SELECT 1":
                release.wait(5)
            return super().execute(statement, params)

    monkeypatch.setattr(db, "LEASE_STOP_WAIT_SECS", 0.1)
    lease = db._ScrapeJobLease(Stuck(idle=60), 42, key=7, heartbeat_secs=0.01)
    time.sleep(0.05)
    assert lease.stop() is False
    release.set()


def test_postgres_engine_turns_on_tcp_keepalives(monkeypatch):
    seen = {}

    def fake_engine(url, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop after engine args")

    monkeypatch.setattr(db, "create_engine", fake_engine)
    with pytest.raises(RuntimeError, match="stop after engine args"):
        db.init("postgresql://u:p@host:5432/x", reconcile_schema=False)
    assert seen["connect_args"]["keepalives"] == 1
    assert seen["connect_args"]["keepalives_idle"] <= 60
