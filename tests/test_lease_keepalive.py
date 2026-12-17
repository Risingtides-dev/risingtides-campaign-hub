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



class _Fresh:
    """A new session from the engine; `free` says whether the lock is free."""

    def __init__(self, pid, free):
        self.pid, self.free, self.closed = pid, free, False

    def execute(self, statement, params=None):
        sql = str(statement)
        if "backend_start" in sql:
            return _Result("1765990000.5")
        if "pg_backend_pid" in sql:
            return _Result(self.pid)
        if "pg_try_advisory_lock" in sql:
            return _Result(self.free)
        return _Result(True)

    def commit(self):
        pass

    def invalidate(self):
        pass

    def close(self):
        self.closed = True


class _Engine:
    def __init__(self, *sessions):
        self.sessions = list(sessions)

    def connect(self):
        return self.sessions.pop(0)


class _Dead(_IdleDroppingConnection):
    def __init__(self):
        super().__init__(idle=60)
        self.dead = True

    def invalidate(self):
        pass

    def close(self):
        pass


def test_a_dead_session_is_replaced_when_the_lock_is_free():
    fresh = _Fresh(pid=99, free=True)
    lease = db._ScrapeJobLease(_Dead(), 42, key=7, heartbeat_secs=3600, engine=_Engine(fresh))
    try:
        lease.assert_held()  # 12-17 13:28: this raised and the whole run failed
        assert lease.connection is fresh and lease.backend_pid == 99 and lease.reacquired == 1
        assert lease.lost_causes == ["ConnectionError"]
    finally:
        lease.stop()


def test_a_lock_another_run_took_is_never_taken_over():
    other = _Fresh(pid=99, free=False)
    lease = db._ScrapeJobLease(_Dead(), 42, key=7, heartbeat_secs=3600, engine=_Engine(other))
    try:
        with pytest.raises(db.ScrapeJobLockLost, match="connection lost"):
            lease.assert_held()
        assert other.closed and lease.reacquired == 0
    finally:
        lease.stop()


def test_re_taking_the_lock_is_bounded():
    engine = _Engine(*[_Fresh(pid=100 + i, free=True) for i in range(5)])
    lease = db._ScrapeJobLease(_Dead(), 42, key=7, heartbeat_secs=3600, engine=engine)
    try:
        for _ in range(db.LEASE_MAX_REACQUIRES):
            lease.connection = _Dead()
            lease.assert_held()
        lease.connection = _Dead()
        with pytest.raises(db.ScrapeJobLockLost):
            lease.assert_held()
    finally:
        lease.stop()


def test_the_receipt_follows_the_lock_to_its_new_session(monkeypatch):
    moved = []
    monkeypatch.setattr(db, "_rebind_cron_log_owner", lambda *a: moved.append(a))
    lease = db._ScrapeJobLease(_Dead(), 42, key=7, backend_start="1.0", heartbeat_secs=3600,
                               engine=_Engine(_Fresh(pid=99, free=True)))
    lease.bound_log = (1577, "campaign_refresh")
    try:
        lease.assert_held()
    finally:
        lease.stop()
    assert moved == [(1577, "campaign_refresh", {"pid": 42, "backend_start": "1.0"},
                      {"pid": 99, "backend_start": "1765990000.5"})]
