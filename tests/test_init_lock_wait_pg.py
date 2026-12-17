"""FAILURES #24 on a real Postgres: an open read on campaigns must not hang boot
or the scrape. Skips where no local Postgres binaries exist (CI)."""
import glob
import os
import shutil
import socket
import subprocess
import threading
import time

import pytest


def _pg_bin():
    found = shutil.which("initdb")
    if found:
        return os.path.dirname(found)
    for cand in sorted(glob.glob("/opt/homebrew/opt/postgresql@*/bin")) + sorted(glob.glob("/usr/lib/postgresql/*/bin")):
        if os.path.exists(os.path.join(cand, "initdb")):
            return cand
    return None


@pytest.fixture(scope="module")
def pg_url(tmp_path_factory):
    bindir = _pg_bin()
    if not bindir:
        pytest.skip("no local Postgres binaries")
    import tempfile
    from pathlib import Path
    root = Path(tempfile.mkdtemp(prefix="hbpg", dir="/tmp"))  # socket paths must be short
    data = root / "data"
    env = dict(os.environ, LC_ALL="C", LANG="C")  # macOS postmaster needs a valid locale
    subprocess.run([f"{bindir}/initdb", "-D", str(data), "-U", "postgres", "-A", "trust"],
                   check=True, capture_output=True, env=env)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    subprocess.run([f"{bindir}/pg_ctl", "-D", str(data), "-o", f"-p {port} -k {root} -h 127.0.0.1",
                    "-l", str(root / "log"), "-w", "start"], check=True, capture_output=True, env=env)
    try:
        subprocess.run([f"{bindir}/createdb", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "hub"],
                       check=True, capture_output=True)
        from campaign_manager import db
        saved = db._engine, db._SessionLocal
        try:
            yield f"postgresql://postgres@127.0.0.1:{port}/hub"
        finally:
            if db._engine is not None and db._engine is not saved[0]:
                db._engine.dispose()
            db._engine, db._SessionLocal = saved  # later tests must not see this cluster
    finally:
        subprocess.run([f"{bindir}/pg_ctl", "-D", str(data), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)


def _hold_read(url):
    import psycopg2
    conn = psycopg2.connect(url)
    cur = conn.cursor()
    cur.execute("SELECT count(*) FROM campaigns")  # transaction stays open
    return conn


def _timed(fn, limit):
    out = {}
    t = threading.Thread(target=lambda: out.update(ok=fn()), daemon=True)
    start = time.monotonic()
    t.start()
    t.join(limit)
    return (None if t.is_alive() else time.monotonic() - start), out


def test_boot_with_an_open_read_on_campaigns_finishes(pg_url):
    from campaign_manager import db
    assert db.init(pg_url) is True  # build the schema once
    holder = _hold_read(pg_url)
    try:
        took, out = _timed(lambda: db.init(pg_url), 240)
    finally:
        holder.rollback()
        holder.close()
    assert took is not None and took < 20, f"boot DDL waited behind a reader ({took})"
    assert out["ok"] is True


def test_scrape_start_never_waits_on_schema_locks(pg_url):
    from campaign_manager import db
    db.init(pg_url)
    holder = _hold_read(pg_url)
    try:
        took, out = _timed(lambda: db.init(pg_url, reconcile_schema=False) and db.schema_drift(), 30)
    finally:
        holder.rollback()
        holder.close()
    assert took is not None and took < 10
    assert out["ok"] == {}



def test_a_killed_lock_session_is_re_taken_and_still_exclusive(pg_url):
    import psycopg2
    from campaign_manager import db
    db.init(pg_url)
    admin = psycopg2.connect(pg_url)
    admin.autocommit = True
    cur = admin.cursor()
    try:
        with db.scrape_job_lease("campaign_refresh") as lease:
            first = lease.backend_pid
            cur.execute("SELECT pg_terminate_backend(%s)", (first,))  # the 13:28 loss
            time.sleep(0.5)
            lease.assert_held()
            assert lease.backend_pid != first and lease.reacquired == 1
            # Still exclusive: nobody else can take the job lock meanwhile.
            with db.scrape_job_lease("campaign_refresh") as other:
                assert other is None
        cur.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")
        assert cur.fetchone()[0] == 0  # released on the new session too
    finally:
        admin.close()



class _CutOff:
    """The client side of a half-open connection: every call fails, while the
    server still keeps the session (and its lock)."""

    def execute(self, *_a, **_k):
        raise ConnectionError("connection reset by peer")

    def commit(self):
        raise ConnectionError("connection reset by peer")

    def invalidate(self):
        pass

    def close(self):
        pass


def test_our_own_half_open_session_is_ended_and_the_lock_re_taken(pg_url):
    import psycopg2
    from campaign_manager import db
    db.init(pg_url)
    admin = psycopg2.connect(pg_url)
    admin.autocommit = True
    cur = admin.cursor()
    try:
        with db.scrape_job_lease("campaign_refresh") as lease:
            first, real = lease.backend_pid, lease.connection
            with lease._mutex:
                lease.connection = _CutOff()  # server still has `first` holding the lock
            lease.assert_held()
            assert lease.backend_pid != first and lease.reacquired == 1
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", (first,))
            assert cur.fetchone()[0] == 0
            real.invalidate()
        cur.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")
        assert cur.fetchone()[0] == 0
    finally:
        admin.close()


def test_a_session_that_is_not_ours_is_never_ended(pg_url):
    import psycopg2
    from campaign_manager import db
    db.init(pg_url)
    key = db._SCRAPE_JOB_LOCK_KEYS["campaign_refresh"]
    other = psycopg2.connect(pg_url)
    other.autocommit = True
    other.cursor().execute("SELECT pg_advisory_lock(%s)", (key,))
    try:
        lease = db._ScrapeJobLease(_CutOff(), 4242, key=key, backend_start="1.0",
                                   heartbeat_secs=3600, engine=db._engine)
        try:
            with pytest.raises(db.ScrapeJobLockLost):
                lease.assert_held()
        finally:
            lease.stop()
        c = other.cursor()
        c.execute("SELECT 1")  # the other run's session is still alive
        assert c.fetchone() == (1,)
    finally:
        other.close()
