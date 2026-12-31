"""Database access layer for the Warner Campaign Manager.

Replaces all JSON/CSV file I/O with Postgres queries via SQLAlchemy.
Falls back to file-based storage if DATABASE_URL is not set.
"""
from __future__ import annotations

import hashlib
import math
import re
import os
import threading
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
import tempfile
from types import SimpleNamespace
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

EST = ZoneInfo("America/New_York")

from sqlalchemy import create_engine, desc, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from campaign_manager.utils.budget import rate_is_known
from campaign_manager.models import (
    Base, Campaign, Creator, MatchedVideo, ScrapeLog, UGCOffer,
    InboxItem, PaypalMemory, InternalCreator, InternalVideoCache,
    InternalScrapeResult, CronLog, NetworkCreator, OutreachMessage,
    InternalCreatorGroup, InternalCreatorGroupMember,
    InternalVideoGroupAttribution,
    TrackerGroup, TrackerGroupAssignment, TrackerName, TrackerCampaignLink,
    TrackerArchive, SoundPin,
    ManyChatMessage,
    NotionMasterPage, NotionSyncLog,
    TidesTrackerSyncLog,
)

_engine = None
_SessionLocal = None
_completion_status_repair_ok: Optional[bool] = None
_completion_status_retry_lock = threading.Lock()
_completion_status_retry_count = 0
_completion_status_retry_after = 0.0
_completion_status_verify_after = 0.0
_COMPLETION_STATUS_LOCK_WAIT_SECONDS = 5.0
_COMPLETION_STATUS_LOCK_POLL_SECONDS = 0.1
_COMPLETION_STATUS_RETRY_BASE_SECONDS = 1.0
_COMPLETION_STATUS_RETRY_MAX_SECONDS = 60.0
_COMPLETION_STATUS_VERIFY_INTERVAL_SECONDS = 30.0


def _sync_columns():
    """Add any model column missing from its live table (idempotent, additive).

    Guards the class of failure where a model column has no ALTER migration, or
    where a column is dropped out-of-band: the next boot re-adds it instead of
    every SELECT 500ing. New columns are added nullable / with the model default;
    existing columns and data are never touched. Postgres-only; per-column
    failures are swallowed so one bad column can't abort startup.
    """
    from sqlalchemy import inspect, text
    insp = inspect(_engine)
    existing_tables = set(insp.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue  # create_all already made it with the full current schema
        have = {col["name"] for col in insp.get_columns(table.name)}
        for col in table.columns:
            # This column has a data-preserving, versioned repair below. The
            # generic sync would add it nullable and prevent that migration's
            # ADD COLUMN DEFAULT from backfilling existing rows.
            if table.name == "campaigns" and col.name == "completion_status":
                continue
            if col.name in have:
                continue
            ddl = col.type.compile(_engine.dialect)
            try:
                with _SessionLocal() as s:
                    s.execute(text(
                        f'ALTER TABLE {table.name} '
                        f'ADD COLUMN IF NOT EXISTS "{col.name}" {ddl}'
                    ))
                    s.commit()
            except Exception:
                pass


# Tables the campaign refresh reads or writes. tests/test_contracts.py derives
# this set from the scrape modules' db calls and fails CI when it falls behind.
SCRAPE_TABLES = frozenset({
    "account_identities", "campaign_removed_posts", "campaigns", "creators", "cron_log",
    "internal_creator_group_members", "internal_creators", "internal_scrape_results",
    "internal_video_cache", "internal_video_group_attribution", "matched_videos",
    "scrape_logs", "sound_pins", "tides_tracker_sync_log", "tracker_archives",
    "tracker_campaign_links", "ugc_offers",
})


def schema_drift(tables=None) -> Dict[str, List[str]]:
    """FAILURES #23: tables/columns the code needs that the database lacks
    (after the boot self-heal has tried to add them). Read-only. `tables`
    limits the check (the scrape passes SCRAPE_TABLES, so a website-only
    column never stops a scrape)."""
    from sqlalchemy import inspect
    if _engine is None:
        return {}
    wanted = None if tables is None else set(tables)
    insp = inspect(_engine)
    tables = set(insp.get_table_names())
    missing: Dict[str, List[str]] = {}
    for table in Base.metadata.sorted_tables:
        if wanted is not None and table.name not in wanted:
            continue
        if table.name not in tables:
            missing[table.name] = ["<table>"]
            continue
        have = {col["name"] for col in insp.get_columns(table.name)}
        lacking = sorted(c.name for c in table.columns if c.name not in have)
        if lacking:
            missing[table.name] = lacking
    return missing


def dialect_insert(table):
    """Dialect-aware INSERT construct for upserts.

    Production is Postgres, the test suite runs in-memory sqlite — both
    dialects support ``on_conflict_do_nothing`` / ``on_conflict_do_update``,
    but each needs its own Insert construct. This helper was referenced by
    ``notion_sync._apply_membership_diff`` (and pinned by
    tests/backend/test_upsert_dialect_compile.py) but never landed in db.py
    — every membership insert raised AttributeError, which the resolver
    swallowed per-row as "resolve_failed". Prod ran with 0 membership rows
    for months while the cron logged success.
    """
    name = getattr(getattr(_engine, "dialect", None), "name", "")
    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        return pg_insert(table)
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    return sqlite_insert(table)


def _sql_greatest(current, incoming):
    """GREATEST(COALESCE(a,0), COALESCE(b,0)) — keep the larger of the
    stored and incoming value in an upsert. Postgres spells it GREATEST;
    sqlite's scalar ``max()`` takes two args and does the same job."""
    name = getattr(getattr(_engine, "dialect", None), "name", "")
    fn = func.greatest if name == "postgresql" else func.max
    return fn(func.coalesce(current, 0), func.coalesce(incoming, 0))


_ADD_COLUMN = re.compile(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS \"?(\w+)\"?", re.IGNORECASE)
_SET_DEFAULT = re.compile(r"ALTER TABLE (\w+) ALTER COLUMN (\w+) SET DEFAULT (.+)$", re.IGNORECASE)
_CREATE_INDEX = re.compile(r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS (\w+)", re.IGNORECASE)


def _ddl_still_needed(session, statement: str) -> bool:
    """FAILURES #24: schema DDL takes a table lock even when it changes
    nothing, so a boot behind a long query waited (or timed out). Read the
    catalog first; only run DDL that would change something."""
    sa = __import__("sqlalchemy")
    m = _ADD_COLUMN.match(statement)
    if m:
        return session.execute(sa.text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = :t AND column_name = :c"), {"t": m.group(1), "c": m.group(2)}).first() is None
    m = _SET_DEFAULT.match(statement)
    if m:
        current = session.execute(sa.text(
            "SELECT column_default FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = :t AND column_name = :c"), {"t": m.group(1), "c": m.group(2)}).scalar()
        wanted = m.group(3).split("::")[0].strip().lower()
        return not (current or "").lower().startswith(wanted)
    m = _CREATE_INDEX.match(statement)
    if m:
        return session.execute(sa.text(
            "SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() AND indexname = :i"),
            {"i": m.group(1)}).first() is None
    return True


class _RepairSession(Session):
    """Session for boot schema repair: DDL the catalog shows is already in
    place is skipped, because Postgres takes the table lock even for
    `ADD COLUMN IF NOT EXISTS` that changes nothing."""

    def execute(self, statement, params=None, **kw):
        sql = getattr(statement, "text", None)
        if isinstance(sql, str) and not _ddl_still_needed(self, sql.strip()):
            return _SKIPPED_DDL
        return super().execute(statement, params, **kw)


_SKIPPED_DDL = SimpleNamespace(rowcount=0, first=lambda: None, scalar=lambda: None,
                               fetchall=lambda: [], all=lambda: [])


def _run_schema_statements(session, statements) -> int:
    """Run only the statements still needed, each waiting at most 5 s for a lock."""
    sa = __import__("sqlalchemy")
    session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    ran = 0
    for statement in statements:
        if _ddl_still_needed(session, statement):
            session.execute(sa.text(statement))
            ran += 1
    return ran


def _self_heal_chartmetric_columns():
    """Add and normalize the additive Chartmetric campaign columns."""
    try:
        with _SessionLocal() as s:
            statements = (
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS chartmetric_track_id BIGINT NULL",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS chartmetric_link TEXT DEFAULT ''",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS chartmetric_autolink_checked_at TIMESTAMP NULL",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS chartmetric_link_status VARCHAR(32) DEFAULT ''",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS chartmetric_link_detail TEXT DEFAULT ''",
                "UPDATE campaigns SET chartmetric_link_status = '' WHERE chartmetric_link_status IS NULL",
                "UPDATE campaigns SET chartmetric_link_detail = '' WHERE chartmetric_link_detail IS NULL",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS end_date VARCHAR(20) DEFAULT ''",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS end_date_auto BOOLEAN DEFAULT FALSE",
                "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS attribution_overrides JSONB DEFAULT '{}'::jsonb",
                "UPDATE campaigns SET attribution_overrides = '{}'::jsonb WHERE attribution_overrides IS NULL",
                "ALTER TABLE campaigns ALTER COLUMN attribution_overrides SET DEFAULT '{}'::jsonb",
                "UPDATE campaigns SET end_date_auto = FALSE WHERE end_date_auto IS NULL",
                "ALTER TABLE campaigns ALTER COLUMN end_date_auto SET DEFAULT FALSE",
            )
            _run_schema_statements(s, statements)
            s.commit()
    except Exception:
        pass


def _self_heal_payout_columns():
    """Additive payout schema: unique token index + non-NULL flags.

    Mirrors scripts/migrations/creator_payout_round1.sql. Expand-only and
    idempotent, safe for 4 gunicorn workers booting at once.
    """
    log = __import__("logging").getLogger(__name__)
    sa = __import__("sqlalchemy")
    statements = (
        "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS creator_brief TEXT DEFAULT ''",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS trust_override VARCHAR(16) DEFAULT ''",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_method VARCHAR(20) DEFAULT ''",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_destination VARCHAR(255) DEFAULT ''",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_token VARCHAR(64) NULL",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_updated_at TIMESTAMP NULL",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_confirmed_by_creator BOOLEAN DEFAULT FALSE",
        "ALTER TABLE creator_profiles ADD COLUMN IF NOT EXISTS payout_change_flagged BOOLEAN DEFAULT FALSE",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_creator_profiles_payout_token "
        "ON creator_profiles (payout_token)",
        "UPDATE creator_profiles SET payout_method = '' WHERE payout_method IS NULL",
        "UPDATE creator_profiles SET payout_destination = '' WHERE payout_destination IS NULL",
        "UPDATE creator_profiles SET payout_confirmed_by_creator = FALSE "
        "WHERE payout_confirmed_by_creator IS NULL",
        "UPDATE creator_profiles SET payout_change_flagged = FALSE WHERE payout_change_flagged IS NULL",
    )
    try:
        with _SessionLocal() as s:
            _run_schema_statements(s, statements)
            s.commit()
    except Exception as exc:
        # A concurrent worker may win the CREATE INDEX race; anything else
        # is worth seeing in the logs but must not block boot.
        log.warning("payout column self-heal failed: %s", exc)


def _completion_status_schema_verified(version: str) -> bool:
    """Read-only: is the completion_status migration recorded and intact?"""
    from sqlalchemy import text
    try:
        with _SessionLocal() as s:
            applied = s.execute(text(
                "SELECT 1 FROM campaign_schema_migrations WHERE version = :v"), {"v": version}).first()
            schema = s.execute(text(
                "SELECT column_default, is_nullable FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'campaigns' "
                "AND column_name = 'completion_status'")).mappings().one_or_none()
            nulls = s.execute(text(
                "SELECT COUNT(*) FROM campaigns WHERE completion_status IS NULL")).scalar_one() if schema else 1
            s.rollback()
    except Exception:
        return False
    return bool(applied and schema and "'none'" in (schema["column_default"] or "")
                and schema["is_nullable"] == "YES" and not nulls)


def _self_heal_completion_status() -> bool:
    """Restore the active-campaign invariant with a bounded Postgres migration.

    The generic additive column sync deliberately excludes this field: adding
    it nullable first would make ``ADD COLUMN IF NOT EXISTS ... DEFAULT`` a
    no-op, leaving old rows NULL and invisible to ``!= 'completed'`` queries.
    The migration is serialized across app workers, transactional, repeatable
    even after later schema drift, and records its allowlisted version.
    """
    global _completion_status_repair_ok, _completion_status_retry_count
    global _completion_status_retry_after, _completion_status_verify_after
    if not _engine or _engine.dialect.name != "postgresql":
        _completion_status_repair_ok = True
        _completion_status_retry_count = 0
        _completion_status_retry_after = 0.0
        _completion_status_verify_after = 0.0
        return True

    import logging
    from sqlalchemy import text

    logger = logging.getLogger(__name__)
    lock_key = 1685289074  # stable application lock namespace
    version = "2026_10_04_campaign_completion_status_v1"
    acquired = False
    last_error = None
    if _completion_status_schema_verified(version):
        # Already migrated and intact: no DDL, so no table lock at boot.
        _completion_status_repair_ok = True
        _completion_status_retry_count = 0
        _completion_status_retry_after = 0.0
        _completion_status_verify_after = time.monotonic() + _COMPLETION_STATUS_VERIFY_INTERVAL_SECONDS
        return True
    try:
        # PostgreSQL's transaction advisory lock has no timeout setting. Poll
        # try-lock instead, with a hard five-second budget, so a wedged boot
        # cannot wait forever behind another worker.
        attempts = max(1, int(_COMPLETION_STATUS_LOCK_WAIT_SECONDS /
                              _COMPLETION_STATUS_LOCK_POLL_SECONDS))
        for _attempt in range(attempts):
            with _SessionLocal() as s:
                acquired = bool(s.execute(
                    text("SELECT pg_try_advisory_xact_lock(:key)"),
                    {"key": lock_key},
                ).scalar())
                if acquired:
                    try:
                        s.execute(text("SET LOCAL lock_timeout = '5s'"))
                        s.execute(text(
                            "CREATE TABLE IF NOT EXISTS campaign_schema_migrations ("
                            "version VARCHAR(100) PRIMARY KEY, "
                            "applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
                        ))
                        s.execute(text(
                            "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS "
                            "completion_status VARCHAR(20) DEFAULT 'none'"
                        ))
                        s.execute(text(
                            "UPDATE campaigns SET completion_status = 'none' "
                            "WHERE completion_status IS NULL"
                        ))
                        s.execute(text(
                            "ALTER TABLE campaigns ALTER COLUMN completion_status "
                            "SET DEFAULT 'none'"
                        ))
                        s.execute(text(
                            "INSERT INTO campaign_schema_migrations (version) "
                            "VALUES (:version) ON CONFLICT (version) DO NOTHING"
                        ), {"version": version})
                        schema = s.execute(text(
                            "SELECT column_default, is_nullable "
                            "FROM information_schema.columns "
                            "WHERE table_schema = current_schema() "
                            "AND table_name = 'campaigns' "
                            "AND column_name = 'completion_status'"
                        )).mappings().one_or_none()
                        nulls = s.execute(text(
                            "SELECT COUNT(*) FROM campaigns "
                            "WHERE completion_status IS NULL"
                        )).scalar_one()
                        if (not schema or "'none'" not in (schema["column_default"] or "")
                                or schema["is_nullable"] != "YES" or nulls):
                            raise RuntimeError("completion_status schema verification failed")
                        s.commit()
                    except Exception:
                        s.rollback()
                        raise
                    _completion_status_repair_ok = True
                    _completion_status_retry_count = 0
                    _completion_status_retry_after = 0.0
                    _completion_status_verify_after = (
                        time.monotonic() + _COMPLETION_STATUS_VERIFY_INTERVAL_SECONDS
                    )
                    return True
                s.rollback()
            time.sleep(_COMPLETION_STATUS_LOCK_POLL_SECONDS)
        last_error = RuntimeError(
            "completion_status migration lock unavailable after "
            f"{_COMPLETION_STATUS_LOCK_WAIT_SECONDS:g} seconds"
        )
    except Exception as exc:
        last_error = exc

    _completion_status_repair_ok = False
    _completion_status_retry_count += 1
    retry_delay = min(
        _COMPLETION_STATUS_RETRY_BASE_SECONDS * (2 ** (_completion_status_retry_count - 1)),
        _COMPLETION_STATUS_RETRY_MAX_SECONDS,
    )
    _completion_status_retry_after = time.monotonic() + retry_delay
    logger.error(
        "campaign completion_status schema repair failed: %s",
        last_error,
        exc_info=(type(last_error), last_error, last_error.__traceback__),
    )
    return False


def completion_status_repair_ok() -> bool:
    """Verify and repair schema with bounded cadence and retry backoff.

    A process-local non-blocking guard prevents simultaneous readiness probes
    from stampeding PostgreSQL after a transient startup/DDL failure. Successful
    state is re-verified periodically so later out-of-band drift is repaired.
    """
    global _completion_status_repair_ok, _completion_status_retry_after
    global _completion_status_verify_after
    now = time.monotonic()
    if (_completion_status_repair_ok is False and now < _completion_status_retry_after):
        return False
    if (_completion_status_repair_ok is not False
            and now < _completion_status_verify_after):
        return True
    if not _completion_status_retry_lock.acquire(blocking=False):
        # The cached result is stale when its verification deadline has passed.
        # Fail closed while the owning probe reconciles drift so a sibling
        # health request cannot start scheduled work on an unverified schema.
        return (_completion_status_repair_ok is not False
                and time.monotonic() < _completion_status_verify_after)
    try:
        now = time.monotonic()
        if (_completion_status_repair_ok is False
                and now < _completion_status_retry_after):
            return False
        if (_completion_status_repair_ok is not False
                and now < _completion_status_verify_after):
            return True
        if _completion_status_repair_ok is not False:
            try:
                if _verify_completion_status_schema():
                    _completion_status_verify_after = (
                        time.monotonic() + _COMPLETION_STATUS_VERIFY_INTERVAL_SECONDS
                    )
                    return True
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning(
                    "campaign completion_status drift verification failed: %s", exc
                )
            # Drift or failed verification enters the repair path immediately.
            _completion_status_repair_ok = False
            _completion_status_retry_after = 0.0
        _self_heal_completion_status()
        return _completion_status_repair_ok is not False
    finally:
        _completion_status_retry_lock.release()


def _verify_completion_status_schema() -> bool:
    """Cheap, read-only check used to detect drift between repair runs."""
    if not _engine or _engine.dialect.name != "postgresql":
        return True
    from sqlalchemy import text
    with _SessionLocal() as s:
        schema = s.execute(text(
            "SELECT column_default, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema = current_schema() "
            "AND table_name = 'campaigns' "
            "AND column_name = 'completion_status'"
        )).mappings().one_or_none()
        if (not schema or "'none'" not in (schema["column_default"] or "")
                or schema["is_nullable"] != "YES"):
            return False
        return s.execute(text(
            "SELECT NOT EXISTS (SELECT 1 FROM campaigns "
            "WHERE completion_status IS NULL)"
        )).scalar_one()


def init(database_url: Optional[str] = None, *, reconcile_schema: bool = True):
    """Initialize the database connection and create tables."""
    global _engine, _SessionLocal

    url = database_url or os.environ.get("DATABASE_URL", "")
    if not url:
        return False

    # Railway uses postgres:// but SQLAlchemy 2.x needs postgresql://
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    # Pin the driver we actually ship (psycopg2-binary). SQLAlchemy 2.1+
    # resolves bare postgresql:// to psycopg v3, which isn't installed.
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)

    # hide_parameters: DB errors must not echo bound values (payout tokens,
    # payment destinations) into tracebacks and Railway logs.
    # TCP keepalives: a proxy between here and Postgres (Railway's) drops a
    # connection that sends nothing for several minutes. The scrape lock's
    # session idles through the whole external scrape.
    connect_args = {}
    if url.startswith("postgresql+psycopg2://"):
        connect_args = {"keepalives": 1, "keepalives_idle": 30,
                        "keepalives_interval": 10, "keepalives_count": 5}
    _engine = create_engine(
        url, pool_pre_ping=True, pool_size=5, max_overflow=10, hide_parameters=True,
        connect_args=connect_args,
    )
    _SessionLocal = sessionmaker(bind=_engine)

    if not reconcile_schema:
        return True

    # FAILURES #24: schema repair runs on its own short-lived pool whose
    # sessions give up on a table lock after 5 s. A busy table then skips that
    # step (each block below already tolerates failure) instead of blocking
    # boot, and the queued lock no longer stalls every reader behind it.
    if getattr(getattr(_engine, "dialect", None), "name", "") == "postgresql":
        main_engine, main_sessions = _engine, _SessionLocal
        repair_args = dict(connect_args, options="-c lock_timeout=5000")
        repair = create_engine(url, pool_size=2, max_overflow=2, hide_parameters=True,
                               connect_args=repair_args)
        _engine, _SessionLocal = repair, sessionmaker(bind=repair, class_=_RepairSession)
        try:
            return _reconcile_schema()
        finally:
            repair.dispose()
            _engine, _SessionLocal = main_engine, main_sessions
    return _reconcile_schema()


def _reconcile_schema() -> bool:
    """Create missing tables and run the additive repairs (see init)."""
    global _engine, _SessionLocal

    # Create all tables.
    #
    # `create_all` does a reflection pass and only issues CREATE for tables
    # that look missing — but gunicorn boots 4 workers in parallel, all of
    # which call into here, and the reflection / CREATE window is racy.
    # Two workers can both observe a new table as missing and both try to
    # CREATE it; the loser crashes with `DuplicateTable` /
    # `pg_class_relname_nsp_index` and gunicorn marks the worker dead.
    #
    # We swallow that specific failure mode so worker N+1 boots fine when
    # worker N already won the create race. Anything else still raises
    # so a genuinely broken migration surfaces loudly.
    try:
        Base.metadata.create_all(_engine)
    except Exception as exc:
        msg = str(exc)
        if "already exists" in msg or "pg_class_relname_nsp_index" in msg:
            pass
        else:
            raise

    # Repair the one field whose NULL state hides active campaigns. This runs
    # before generic column reconciliation and is skipped there intentionally.
    _self_heal_completion_status()

    # Reconcile columns. create_all() creates missing *tables* but NEVER adds a
    # new column to a table that already exists — and it can't restore a column
    # that was dropped out-of-band. Any model column the live table lacks makes
    # every SELECT of that model throw UndefinedColumn -> 500 (this is what took
    # /api/campaigns down when `campaigns.status` went missing). Auto-add any
    # model column the table is missing so the schema self-heals on boot,
    # instead of relying on the hand-maintained ALTER blocks below.
    # NOTE: the dead `status` column is dropped as a DELIBERATE one-time
    # migration AFTER this code deploys (so no running code references it),
    # NOT here. Auto-running schema DROPs on every db.init() broke prod once
    # already — see scripts/migrations/drop_campaigns_status.sql.
    _sync_columns()

    # Add tracker columns if missing
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS tracker_campaign_id VARCHAR(100)"
                )
            )
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS tracker_url TEXT DEFAULT ''"
                )
            )
            s.commit()
    except Exception:
        pass

    # Fix: null out empty notion_page_id values so unique constraint works
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "UPDATE campaigns SET notion_page_id = NULL WHERE notion_page_id = ''"
                )
            )
            s.commit()
    except Exception:
        pass

    # One-time cleanup: delete pre-EST-fix scrape results (saved as UTC)
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "DELETE FROM internal_scrape_results "
                    "WHERE scraped_at < '2026-02-25'"
                )
            )
            s.commit()
    except Exception:
        pass

    # Add niches column to creators if missing
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE creators ADD COLUMN IF NOT EXISTS niches JSONB DEFAULT '[]'::jsonb"
                )
            )
            s.commit()
    except Exception:
        pass

    # Add display_name + niche to internal_creators
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE internal_creators ADD COLUMN IF NOT EXISTS display_name VARCHAR(255) DEFAULT ''"
                )
            )
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE internal_creators ADD COLUMN IF NOT EXISTS niche VARCHAR(100) DEFAULT ''"
                )
            )
            s.commit()
    except Exception:
        pass

    # Add TikTok scraper label fields to campaigns
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS tt_artist_label VARCHAR(255) DEFAULT ''"
                )
            )
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS tt_track_name VARCHAR(255) DEFAULT ''"
                )
            )
            s.commit()
    except Exception:
        pass

    # Add match_strategy field to campaigns. "fuzzy" preserves existing
    # behavior; "strict" disables fuzzy fallback for original sound campaigns
    # where multiple campaigns share an artist (Stella Lefty I-Know-I-Know
    # vs Boston) — fuzzy fallback was causing cross-campaign false positives.
    try:
        with _SessionLocal() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS match_strategy VARCHAR(20) DEFAULT 'fuzzy'"
                )
            )
            s.commit()
    except Exception:
        pass

    # Allow the same handle once per platform on a campaign (TikTok + IG
    # bookings of one creator). Backfill NULL/blank platforms first so the
    # new unique key can't be sidestepped by NULLs.
    try:
        with _SessionLocal() as s:
            sa = __import__("sqlalchemy")
            s.execute(sa.text(
                "UPDATE creators SET platform = 'tiktok' "
                "WHERE platform IS NULL OR platform = ''"
            ))
            s.execute(sa.text(
                "ALTER TABLE creators DROP CONSTRAINT IF EXISTS uq_campaign_creator"
            ))
            s.execute(sa.text(
                "DO $$ BEGIN "
                "IF NOT EXISTS (SELECT 1 FROM pg_constraint "
                "WHERE conname = 'uq_campaign_creator_platform') THEN "
                "ALTER TABLE creators ADD CONSTRAINT uq_campaign_creator_platform "
                "UNIQUE (campaign_id, username, platform); "
                "END IF; END $$;"
            ))
            s.commit()
    except Exception as e:
        __import__("logging").getLogger(__name__).warning(
            "creators per-platform unique key migration failed: %s", e
        )

    # Chartmetric track link for pop-score (Spotify popularity) tracking.
    _self_heal_chartmetric_columns()

    # Creator payout columns (Round 1). _sync_columns adds the bare columns;
    # this adds the token's unique index and normalizes NULL flags.
    _self_heal_payout_columns()

    # Add tracking-workflow + match metadata to matched_videos.
    # - first_seen_at: when the cron first matched this video (used by
    #   the Scrape Tasks tab to show "new since" filtering)
    # - tracked_at: set when a human marks "I copied this into Cobrand"
    # - tracked_by: optional audit trail
    # - match_strategy: how the match was found (sound_id|fuzzy|internal_creator)
    try:
        with _SessionLocal() as s:
            sa = __import__("sqlalchemy")
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS first_seen_at TIMESTAMP NULL"
            ))
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS tracked_at TIMESTAMP NULL"
            ))
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS tracked_by VARCHAR(100) DEFAULT ''"
            ))
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS match_strategy VARCHAR(50) DEFAULT ''"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_matched_videos_tracked_at "
                "ON matched_videos (tracked_at)"
            ))

            # Soft-dismiss columns for false-positive matches (issue #32).
            # Dismissed rows are hidden from the tracking queue and excluded
            # from campaign view/engagement totals.
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS dismissed_at TIMESTAMP NULL"
            ))
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS dismissed_by VARCHAR(100) DEFAULT ''"
            ))
            s.execute(sa.text(
                "ALTER TABLE matched_videos "
                "ADD COLUMN IF NOT EXISTS dismissed_reason TEXT DEFAULT ''"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_matched_videos_dismissed_at "
                "ON matched_videos (dismissed_at)"
            ))

            # Explicit cluster -> TidesTracker link (CAMP cluster work).
            # A cluster of pages maps 1:1 to a Cobrand sheet / tracker UUID.
            s.execute(sa.text(
                "ALTER TABLE internal_creator_groups "
                "ADD COLUMN IF NOT EXISTS tracker_id VARCHAR(64) NULL"
            ))
            # Enforce the 1:1 invariant in the schema: no two clusters may pin
            # the same tracker. Partial so the many NULL (unpinned) groups are
            # exempt -- only set tracker_ids must be unique.
            s.execute(sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_internal_groups_tracker_id "
                "ON internal_creator_groups (tracker_id) WHERE tracker_id IS NOT NULL"
            ))

            # Backfill first_seen_at for any pre-existing row that doesn't
            # have one yet. Idempotent because the WHERE clause only catches
            # NULLs, and once stamped a row never goes back.
            s.execute(sa.text(
                "UPDATE matched_videos "
                "SET first_seen_at = NOW() "
                "WHERE first_seen_at IS NULL"
            ))
            # NOTE: the previous boot-time auto-track UPDATE was removed.
            # It marked any untracked row older than 5 minutes as tracked
            # on EVERY boot — which nuked the Scrape Tasks queue every
            # deploy. The original "fresh deploy starts with a clean
            # queue" goal was only relevant the day the feature shipped;
            # leaving it in turned every redeploy into a queue-wipe.
            s.commit()
    except Exception:
        pass

    # manychat_messages table is created by Base.metadata.create_all above.
    # No migration block needed -- it's additive only.

    # Notion mirror tables (RTA-6, RTA-7). create_all above handles fresh
    # creation; the explicit CREATE TABLE IF NOT EXISTS + CREATE INDEX IF
    # NOT EXISTS below pin the exact schema (verbatim from the tickets)
    # so the deploy is idempotent even if the SQLAlchemy DDL drifts.
    # Password is deliberately NOT mirrored from Notion (security).
    try:
        with _SessionLocal() as s:
            sa = __import__("sqlalchemy")
            s.execute(sa.text(
                "CREATE TABLE IF NOT EXISTS notion_master_pages ("
                "  notion_page_id        UUID PRIMARY KEY,"
                "  account_username      TEXT NOT NULL,"
                "  notion_group          TEXT,"
                "  notion_subgroup       TEXT,"
                "  poster                TEXT,"
                "  account_type          TEXT,"
                "  page_type             TEXT,"
                "  content_engine        TEXT,"
                "  pipeline              TEXT,"
                "  status                TEXT,"
                "  page_url              TEXT,"
                "  email                 TEXT,"
                "  notes                 TEXT,"
                "  go_live_date          DATE,"
                "  is_complete           BOOLEAN DEFAULT FALSE,"
                "  notion_last_edited_at TIMESTAMPTZ,"
                "  synced_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()"
                ")"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_notion_master_account_username "
                "ON notion_master_pages (LOWER(account_username))"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_notion_master_group "
                "ON notion_master_pages (notion_group)"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_notion_master_poster "
                "ON notion_master_pages (poster)"
            ))

            s.execute(sa.text(
                "CREATE TABLE IF NOT EXISTS notion_sync_log ("
                "  id                  BIGSERIAL PRIMARY KEY,"
                "  started_at          TIMESTAMPTZ NOT NULL,"
                "  finished_at         TIMESTAMPTZ,"
                "  sync_type           TEXT NOT NULL,"
                "  pages_fetched       INTEGER,"
                "  pages_added         INTEGER,"
                "  pages_updated       INTEGER,"
                "  pages_deleted       INTEGER,"
                "  memberships_added   INTEGER,"
                "  memberships_removed INTEGER,"
                "  errors              JSONB,"
                "  triggered_by        TEXT"
                ")"
            ))
            s.commit()
    except Exception:
        pass

    # RTA-13: durable point-in-time attribution of scraped videos to groups.
    # Snapshots the group membership of an account AT scrape time so that
    # re-tagging an account later does not silently rewrite historical
    # attribution.
    try:
        with _SessionLocal() as s:
            sa = __import__("sqlalchemy")
            s.execute(sa.text(
                "CREATE TABLE IF NOT EXISTS internal_video_group_attribution ("
                "  id          BIGSERIAL PRIMARY KEY,"
                "  video_id    BIGINT NOT NULL REFERENCES internal_video_cache(id) ON DELETE CASCADE,"
                "  group_id    BIGINT NOT NULL REFERENCES internal_creator_groups(id),"
                "  resolved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),"
                "  CONSTRAINT uq_ivga_video_group UNIQUE (video_id, group_id)"
                ")"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_ivga_video "
                "ON internal_video_group_attribution (video_id)"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS idx_ivga_group "
                "ON internal_video_group_attribution (group_id)"
            ))
            s.commit()
    except Exception:
        pass

    # Index the hot matched_videos columns the creator-aggregation and
    # sound-matcher paths group by (account, extracted_sound_id). The model
    # marks them index=True so fresh DBs get them via create_all; this adds
    # them to the existing prod table. Not CONCURRENTLY here — runs inside the
    # app's init transaction; for a huge table apply CONCURRENTLY out-of-band.
    try:
        import sqlalchemy as sa
        with _SessionLocal() as s:
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS ix_matched_videos_account "
                "ON matched_videos (account)"
            ))
            s.execute(sa.text(
                "CREATE INDEX IF NOT EXISTS ix_matched_videos_extracted_sound_id "
                "ON matched_videos (extracted_sound_id)"
            ))
            s.commit()
    except Exception:
        pass

    # Backfill stale tracker_url hosts (CAMP-41 / View-Tracker bug). Some
    # campaigns stored tracker_url with the old frontend-tidestracker.vercel.app
    # host, which pins to stale deploys — "View Tracker" sent users to a dead
    # page. Rewrite to the canonical risingtides-tracker.com, preserving the
    # UUID path. Idempotent: the WHERE clause matches nothing once fixed.
    try:
        import sqlalchemy as sa
        with _SessionLocal() as s:
            # Cover both stale hosts the serve-time canonicalizer treats as
            # stale, keeping stored data consistent with the served link.
            # Order matters: 'frontend-tidestracker.vercel.app' CONTAINS
            # 'tidestracker.vercel.app', so replace the longer host first (inner
            # REPLACE) before the bare one (outer) — otherwise the bare swap
            # would leave a broken 'frontend-risingtides-tracker.com' prefix.
            s.execute(sa.text(
                "UPDATE campaigns "
                "SET tracker_url = REPLACE(REPLACE(tracker_url, "
                "  'frontend-tidestracker.vercel.app', 'risingtides-tracker.com'), "
                "  'tidestracker.vercel.app', 'risingtides-tracker.com') "
                "WHERE tracker_url LIKE '%tidestracker.vercel.app%'"
            ))
            s.commit()
    except Exception:
        pass

    return True


def is_active() -> bool:
    """Check if database is initialized and active."""
    return _engine is not None


# ── Tides Tracker stats cache (CAMP-9) — Postgres L2 ──────────────────────
def get_tides_stats_cache(tracker_id: str):
    """Return (submissions_json, api_fetched_at, fetched_at) for a tracker, or
    None. submissions_json is the raw JSONB list (list[dict])."""
    if not tracker_id or not is_active():
        return None
    try:
        from campaign_manager.models import TidesTrackerStatsCache
        with _SessionLocal() as s:
            row = s.get(TidesTrackerStatsCache, tracker_id)
            if row is None:
                return None
            return (row.submissions_json, row.api_fetched_at or "", row.fetched_at)
    except Exception:
        return None


def upsert_tides_stats_cache(
    tracker_id: str, submissions_json, api_fetched_at: str, fetched_at,
    aggregates: Optional[Dict] = None,
):
    """Write-through upsert of one tracker's cached submissions. Best-effort —
    a cache write must never break the request that produced the data.

    ``aggregates`` is {views, likes, comments, shares, post_count} rolled up
    from the submissions at write time, so the campaigns list can read sums
    without parsing the blob (see get_tides_stats_agg). None leaves the
    columns NULL (legacy shape) and readers fall back to the blob.
    """
    if not tracker_id or not is_active():
        return
    try:
        from campaign_manager.models import TidesTrackerStatsCache
        agg = aggregates or {}
        with _SessionLocal() as s:
            stmt = dialect_insert(TidesTrackerStatsCache.__table__).values(
                tracker_id=tracker_id,
                submissions_json=submissions_json,
                api_fetched_at=api_fetched_at or "",
                fetched_at=fetched_at,
                agg_views=agg.get("views"),
                agg_likes=agg.get("likes"),
                agg_comments=agg.get("comments"),
                agg_shares=agg.get("shares"),
                agg_post_count=agg.get("post_count"),
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["tracker_id"],
                set_={
                    "submissions_json": stmt.excluded.submissions_json,
                    "api_fetched_at": stmt.excluded.api_fetched_at,
                    "fetched_at": stmt.excluded.fetched_at,
                    "agg_views": stmt.excluded.agg_views,
                    "agg_likes": stmt.excluded.agg_likes,
                    "agg_comments": stmt.excluded.agg_comments,
                    "agg_shares": stmt.excluded.agg_shares,
                    "agg_post_count": stmt.excluded.agg_post_count,
                },
            )
            s.execute(stmt)
            s.commit()
    except Exception:
        pass


def get_tides_stats_agg(tracker_id: str) -> Optional[Dict]:
    """Cheap freshness + rollup probe for one tracker's L2 cache row.

    Returns {views, likes, comments, shares, post_count, api_fetched_at,
    fetched_at} WITHOUT touching submissions_json — the whole point is that
    the campaigns list can serve totals without deserializing the blob.
    ``post_count`` is None on a legacy row written before the aggregate
    columns existed; callers must fall back to the blob path for those.
    Returns None when the row doesn't exist at all.
    """
    if not tracker_id or not is_active():
        return None
    try:
        from campaign_manager.models import TidesTrackerStatsCache as T
        with _SessionLocal() as s:
            row = s.query(
                T.agg_views, T.agg_likes, T.agg_comments, T.agg_shares,
                T.agg_post_count, T.api_fetched_at, T.fetched_at,
            ).filter(T.tracker_id == tracker_id).first()
            if row is None:
                return None
            return {
                "views": row[0], "likes": row[1], "comments": row[2],
                "shares": row[3], "post_count": row[4],
                "api_fetched_at": row[5] or "", "fetched_at": row[6],
            }
    except Exception:
        return None


# Stable PostgreSQL advisory-lock keys for the two heavy cron jobs.
# A session lock avoids a long transaction during external scraping.
_SCRAPE_JOB_LOCK_KEYS = {
    "campaign_refresh": 0x43414D5052454601,
    "internal_scrape": 0x43414D50494E5401,
    "scrape_capacity": 0x43414D5043415001,
}


class ScrapeJobLockLost(RuntimeError):
    """The dedicated PostgreSQL session no longer owns the scrape lock."""


# The lock session sends a tiny query this often while the scrape runs, so no
# proxy ever sees it idle (12-17: lost after ~9.5 idle minutes).
LEASE_HEARTBEAT_SECS = 60
# Longer than a dead socket takes to fail under the TCP keepalives (~80 s).
LEASE_STOP_WAIT_SECS = 100


class ScrapeJobConnectionLost(ScrapeJobLockLost):
    """The lock's session died (network, proxy, server restart)."""


# A session that dies takes its lock with it. The lease then tries to take the
# lock again on a new session; it succeeds only when no other run holds it, so
# a second scrape still never runs alongside this one. Writes are upserts, so
# carrying on is safe. Bounded so a flapping network still ends the run.
LEASE_MAX_REACQUIRES = 3


class _ScrapeJobLease:
    def __init__(self, connection=None, backend_pid=None, file_fd=None, key=None,
                 backend_start=None, heartbeat_secs: float | None = None, engine=None):
        self.connection = connection
        self.backend_pid = backend_pid
        self.backend_start = backend_start
        self.file_fd = file_fd
        self.key = key
        self.engine = engine
        self.reacquired = 0
        self.lost_causes: list = []
        self.bound_log = None  # (cron log id, job type) whose owner follows the lock
        self._mutex = threading.Lock()
        self._stop = threading.Event()
        self._beat_error: BaseException | None = None
        self._beat = None
        if connection is not None:
            every = LEASE_HEARTBEAT_SECS if heartbeat_secs is None else heartbeat_secs
            self._beat = threading.Thread(target=self._heartbeat, args=(every,),
                                          name="scrape-lease-heartbeat", daemon=True)
            self._beat.start()

    def _heartbeat(self, every: float) -> None:
        while not self._stop.wait(every):
            with self._mutex:
                if self._stop.is_set():
                    return
                try:
                    self.connection.execute(text("SELECT 1"))
                    self.connection.commit()
                    self._beat_error = None
                except Exception as exc:
                    # Keep beating: a brief hiccup must not end the lease.
                    # assert_held's own check decides whether the lock is held.
                    self._beat_error = exc

    def stop(self) -> bool:
        """Stop the heartbeat. True when the caller owns the connection again;
        False when a heartbeat query is still stuck on a dead network, so the
        caller must not touch the connection (invalidate it instead)."""
        self._stop.set()
        if self._beat is not None and self._beat is not threading.current_thread():
            self._beat.join(timeout=LEASE_STOP_WAIT_SECS)
            return not self._beat.is_alive()
        return True

    def assert_held(self):
        """Detect lock loss after a long external scrape, before writes."""
        if self.connection is not None:
            with self._mutex:
                try:
                    self._assert_connection_held()
                except ScrapeJobConnectionLost as exc:
                    if not self._reacquire(exc):
                        raise
        elif self.file_fd is not None:
            try:
                os.fstat(self.file_fd)
            except OSError as exc:
                raise ScrapeJobLockLost("local scrape job lock descriptor lost") from exc

    def _assert_connection_held(self):
        try:
            actual_pid = self.connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            if actual_pid != self.backend_pid:
                raise ScrapeJobLockLost("scrape job lock session changed")
            held = _postgres_advisory_lock_held(
                self.connection, self.backend_pid, self.key
            )
            self.connection.commit()
        except ScrapeJobLockLost:
            raise
        except Exception as exc:
            raise ScrapeJobConnectionLost("scrape job lock connection lost") from exc
        if not held:
            raise ScrapeJobLockLost("scrape job lock no longer held")

    def _take_from_own_dead_session(self, new) -> bool:
        """After a half-open drop the server may still keep our old session,
        and with it the lock. End it only when the lock holder is exactly
        that session (same pid and start time), then take the lock on `new`.
        True when `new` now holds the lock (taken exactly once)."""
        if self.backend_pid is None or not self.backend_start:
            return False
        high, low = self.key >> 32, self.key & 0xFFFFFFFF
        ours = new.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
            "WHERE l.locktype = 'advisory' AND l.granted AND l.pid = :pid "
            "AND CAST(l.classid AS bigint) = :high AND CAST(l.objid AS bigint) = :low AND l.objsubid = 1 "
            "AND EXTRACT(EPOCH FROM a.backend_start)::text = :start)"),
            {"pid": self.backend_pid, "high": high, "low": low, "start": self.backend_start}).scalar_one()
        if not ours:
            return False
        new.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": self.backend_pid})
        new.commit()
        for _ in range(50):  # the server frees the lock as the session exits
            if new.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": self.key}).scalar_one():
                return True
            new.commit()
            time.sleep(0.1)
        return False

    def _reacquire(self, exc: BaseException) -> bool:
        """Called with the mutex held. True when the lock is ours again."""
        cause = type(exc.__cause__ or exc).__name__
        self.lost_causes.append(cause)
        if self.engine is None or self.key is None or self.reacquired >= LEASE_MAX_REACQUIRES:
            return False
        new = None
        try:
            new = self.engine.connect()
            pid = new.execute(text("SELECT pg_backend_pid()")).scalar_one()
            got = bool(new.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": self.key}).scalar_one())
            if not got:
                got = self._take_from_own_dead_session(new)
            start = None
            if got:
                start = new.execute(text(
                    "SELECT EXTRACT(EPOCH FROM backend_start)::text FROM pg_stat_activity "
                    "WHERE pid = pg_backend_pid()")).scalar_one()
            new.commit()
        except Exception as again:
            __import__("logging").getLogger(__name__).warning("scrape lease: lost (%s); re-taking it failed (%s)", cause, type(again).__name__)
            if new is not None:
                try:
                    new.invalidate()
                    new.close()
                except Exception:
                    pass
            return False
        if not got:
            __import__("logging").getLogger(__name__).warning("scrape lease: lost (%s); another run holds the lock now", cause)
            new.close()
            return False
        old, old_owner = self.connection, {"pid": self.backend_pid, "backend_start": self.backend_start}
        self.connection, self.backend_pid, self.backend_start = new, pid, start
        self.reacquired += 1
        try:
            old.invalidate()
            old.close()
        except Exception:
            pass
        __import__("logging").getLogger(__name__).warning("scrape lease: session lost (%s); lock re-taken on a new session (%d)",
                       cause, self.reacquired)
        if self.bound_log is not None:
            _rebind_cron_log_owner(*self.bound_log, old_owner,
                                   {"pid": pid, "backend_start": start})
        return True


def _postgres_advisory_lock_held(connection, backend_pid: int | None, key: int) -> bool:
    """Read the lock table without acquiring or briefly blocking a scrape."""
    high, low = key >> 32, key & 0xFFFFFFFF
    return bool(connection.execute(text(
        "SELECT EXISTS (SELECT 1 FROM pg_locks "
        "WHERE locktype = 'advisory' AND granted "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
        "AND (:pid IS NULL OR pid = :pid) "
        "AND CAST(classid AS bigint) = :high "
        "AND CAST(objid AS bigint) = :low AND objsubid = 1)"
    ), {"pid": backend_pid, "high": high, "low": low}).scalar_one())


def scrape_job_lock_held(job_type: str) -> bool:
    """Whether any PostgreSQL backend holds this job lock; for log reaping."""
    return scrape_job_lock_owner(job_type) is not None


def scrape_job_lock_owner(job_type: str) -> dict | None:
    """Identify the exact PostgreSQL session holding a job-type lease."""
    if job_type not in _SCRAPE_JOB_LOCK_KEYS:
        raise ValueError(f"Unknown scrape job type: {job_type}")
    if _engine is None or _engine.dialect.name != "postgresql":
        return None
    key = _SCRAPE_JOB_LOCK_KEYS[job_type]
    with _engine.connect() as connection:
        row = connection.execute(text(
            "SELECT l.pid, EXTRACT(EPOCH FROM a.backend_start)::text FROM pg_locks l "
            "JOIN pg_stat_activity a ON a.pid = l.pid "
            "WHERE l.locktype = 'advisory' AND l.granted "
            "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
            "AND CAST(l.classid AS bigint) = :high "
            "AND CAST(l.objid AS bigint) = :low AND l.objsubid = 1 LIMIT 1"
        ), {"high": key >> 32, "low": key & 0xFFFFFFFF}).first()
    return {"pid": row[0], "backend_start": row[1]} if row else None


@contextmanager
def scrape_job_lease(job_type: str):
    """Try once to own a heavy scrape across all processes sharing this DB.

    Yield None for a duplicate. Raise on lock-service failure so callers do
    not report an apparently completed job. SQLite/file-mode development uses
    a same-host OS file lock and has no cross-host guarantee.
    """
    if job_type not in _SCRAPE_JOB_LOCK_KEYS:
        raise ValueError(f"Unknown scrape job type: {job_type}")
    key = _SCRAPE_JOB_LOCK_KEYS[job_type]

    if _engine is not None and _engine.dialect.name == "postgresql":
        connection = _engine.connect()
        acquired = False
        backend_pid = None
        lease = None
        try:
            backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            acquired = bool(connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
            ).scalar_one())
            backend_start = None
            if acquired:
                backend_start = connection.execute(text(
                    "SELECT EXTRACT(EPOCH FROM backend_start)::text FROM pg_stat_activity "
                    "WHERE pid = pg_backend_pid()"
                )).scalar_one()
            connection.commit()
            lease = _ScrapeJobLease(connection, backend_pid, key=key,
                                    backend_start=backend_start, engine=_engine) if acquired else None
            yield lease
        finally:
            if lease is not None:
                # The lease may have moved to a new session after a loss.
                connection, backend_pid = lease.connection, lease.backend_pid
            if lease is not None and not lease.stop():
                # A heartbeat is stuck on a dead socket: never share the
                # connection with it. Dropping it frees the lock server-side.
                connection.invalidate()
                acquired = False
            if acquired:
                try:
                    actual_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    if actual_pid == backend_pid:
                        connection.execute(
                            text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                        )
                    connection.commit()
                except Exception:
                    # PostgreSQL releases session locks when the connection dies.
                    connection.invalidate()
            connection.close()
        return

    try:
        import fcntl
    except ImportError as exc:
        raise RuntimeError("local scrape lock requires fcntl or PostgreSQL") from exc
    lock_path = Path(tempfile.gettempdir()) / f"campaign-hub-scrape-{job_type}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            pass
        yield _ScrapeJobLease(file_fd=fd) if acquired else None
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def get_session() -> Session:
    """Get a new database session."""
    if not _SessionLocal:
        raise RuntimeError("Database not initialized. Call db.init() first.")
    return _SessionLocal()


def stats_pull_contract_problems() -> List[str]:
    """Format changes the newest tracker stats pull refused (FAILURES #23).

    The stats pull runs on the web app's scheduler, away from the Studio's
    alert route. The scrape reads the pull's newest audit row, so the same
    `hub-contract-*` alert is raised while the problem lasts and closes on
    the first clean pull."""
    s = get_session()
    try:
        row = (s.query(TidesTrackerSyncLog)
               .filter(TidesTrackerSyncLog.sync_type == "pull")
               .order_by(TidesTrackerSyncLog.id.desc())
               .first())
        errors = list(row.errors or []) if row is not None else []
    finally:
        s.close()
    details = {str(e.get("detail") or "")[:200] for e in errors
               if isinstance(e, dict) and e.get("error_kind") == "contract"}
    return sorted(details)[:3]


STATS_PULL_FALLBACK_GAP_MINUTES = 30


def stats_pull_staleness(now: Optional[datetime] = None) -> Optional[str]:
    """Why the tracker stats pull looks stopped, or None when it is on time.

    The pull's interval is set in the web app's environment, which the Studio
    cannot see, so the normal gap is learned from the newest pull rows
    (median of up to 8 gaps; 30 min until there are 3). Stale means the
    newest row is older than 3x that gap plus 30 min."""
    from datetime import timezone as _tz
    s = get_session()
    try:
        starts = [r[0] for r in s.query(TidesTrackerSyncLog.started_at)
                  .filter(TidesTrackerSyncLog.sync_type == "pull")
                  .order_by(TidesTrackerSyncLog.id.desc())
                  .limit(9)]
    finally:
        s.close()
    starts = [t if t.tzinfo else t.replace(tzinfo=_tz.utc) for t in starts if t is not None]
    if not starts:
        return "no tracker stats pull has been logged"
    gaps = sorted((a - b).total_seconds() / 60 for a, b in zip(starts, starts[1:]) if a > b)
    typical = gaps[len(gaps) // 2] if len(gaps) >= 3 else STATS_PULL_FALLBACK_GAP_MINUTES
    limit = 3 * typical + 30
    age = ((now or datetime.now(_tz.utc)) - starts[0]).total_seconds() / 60
    if age <= limit:
        return None
    return (f"newest tracker stats pull is {age:.0f} min old; it normally runs every "
            f"{typical:.0f} min (stale after {limit:.0f})")


# ── Campaign CRUD ─────────────────────────────────────────────────────

def _canonical_sound_url(value: str) -> Optional[str]:
    """Normalize HTTP(S) URLs to the identity used for campaign uniqueness."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > 2048 or any(ord(char) < 32 for char in raw):
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        return None
    try:
        host = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    return urlunsplit((scheme, host, parsed.path or "/", parsed.query, ""))


CAMPAIGN_SLUG_MAX = 255  # Campaign.slug is String(255)


def round_slug(base_slug: str, number: int) -> str:
    """``<base>_round_<N>``, trimming the base so the slug fits the column.

    A trimmed base keeps a digest of the full base, so two long bases that
    differ only past the cut never share a round slug (or a round family).
    """
    suffix = f"_round_{number}"
    if len(base_slug) + len(suffix) <= CAMPAIGN_SLUG_MAX:
        return base_slug + suffix
    digest = "_" + hashlib.sha256(base_slug.encode("utf-8")).hexdigest()[:12]
    return base_slug[:CAMPAIGN_SLUG_MAX - len(suffix) - len(digest)] + digest + suffix


_UUID_HEX_RE = re.compile(r"[0-9a-f]{32}")


def normalize_notion_page_id(value) -> str:
    """Canonical CRM page id: a UUID (with or without hyphens) becomes the
    lowercase hyphenated form; anything else is only stripped."""
    raw = str(value or "").strip()
    compact = raw.lower().replace("-", "")
    if _UUID_HEX_RE.fullmatch(compact):
        return f"{compact[:8]}-{compact[8:12]}-{compact[12:16]}-{compact[16:20]}-{compact[20:]}"
    return raw


def _notion_page_id_key(value) -> str:
    """Identity key for comparing page ids stored in either UUID format."""
    return str(value or "").strip().lower().replace("-", "")


def _notion_page_id_matches(page_id: str):
    """SQL filter matching rows whose stored page id has ``page_id``'s identity."""
    column_key = func.replace(func.lower(func.trim(Campaign.notion_page_id)), "-", "")
    return column_key == _notion_page_id_key(page_id)


def is_round_of(slug: str, base_slug: str) -> bool:
    """True when ``slug`` is ``base_slug`` or one of its ``round_slug`` siblings."""
    if not slug or not base_slug:
        return False
    if slug == base_slug:
        return True
    match = re.fullmatch(r".*_round_(\d+)", slug)
    return bool(match) and slug == round_slug(base_slug, int(match.group(1)))


def _is_round_sibling(other, meta: Dict, round_family: str) -> bool:
    """True when ``other`` is another round of the same artist+song as ``meta``.

    The Notion intake path only relaxes the duplicate-sound guard for a repeat
    booking: a campaign in the incoming slug's round family with the same
    artist and song, arriving under a different round or CRM page. Any other
    sound reuse (a different song, or a campaign outside the family) is refused.
    """
    if not is_round_of(other.slug or "", round_family):
        return False
    other_artist = (other.artist or "").strip().lower()
    other_song = (other.song or "").strip().lower()
    meta_artist = (meta.get("artist") or "").strip().lower()
    meta_song = (meta.get("song") or "").strip().lower()
    if not (other_artist and other_song and meta_artist and meta_song):
        return False
    if other_artist != meta_artist or other_song != meta_song:
        return False
    # Round isolation needs a dated boundary on one shared sound ID; an
    # undated campaign counts every post, so both bookings would claim the
    # same delivery. Without both dates and a matching sound ID, refuse.
    from campaign_manager.utils.helpers import round_start_date
    if round_start_date(other.start_date) is None or round_start_date(meta.get("start_date")) is None:
        return False
    other_sound_id = str(other.sound_id or "").strip()
    meta_sound_id = str(meta.get("sound_id") or "").strip()
    if len(meta_sound_id) < 5 or meta_sound_id == "-" or other_sound_id != meta_sound_id:
        return False
    round_differs = (other.round or "").strip().lower() != (meta.get("round") or "").strip().lower()
    page_differs = _notion_page_id_key(other.notion_page_id) != _notion_page_id_key(meta.get("notion_page_id"))
    return round_differs or page_differs


def _has_duplicate_campaign_sound_url(session, canonical_url: str, *, exclude_slug: Optional[str] = None,
                                      allow_round_sibling_for: Optional[Dict] = None,
                                      round_family: Optional[str] = None) -> bool:
    query = session.query(
        Campaign.slug, Campaign.official_sound, Campaign.artist,
        Campaign.song, Campaign.round, Campaign.notion_page_id,
        Campaign.start_date, Campaign.sound_id,
    )
    if exclude_slug is not None:
        query = query.filter(Campaign.slug != exclude_slug)
    for other in query:
        if _canonical_sound_url(other.official_sound or "") != canonical_url:
            continue
        if (allow_round_sibling_for is not None and round_family
                and _is_round_sibling(other, allow_round_sibling_for, round_family)):
            continue
        return True
    return False


def _check_sound_url_write(session, campaign: Campaign, meta: Dict, expected_official_sound: Optional[str],
                           *, round_family: Optional[str] = None) -> Optional[str]:
    """Validate a legacy whole-campaign sound URL write inside its transaction."""
    current = campaign.official_sound or ""
    candidate = meta.get("official_sound") or ""
    canonical = _canonical_sound_url(candidate)
    if canonical is None:
        return None
    previous = _canonical_sound_url(current)
    if expected_official_sound is not None and current != expected_official_sound:
        return "conflict"
    if canonical == previous:
        return None
    if not isinstance(expected_official_sound, str):
        return "missing_revision"
    if _has_duplicate_campaign_sound_url(
        session, canonical, exclude_slug=campaign.slug,
        allow_round_sibling_for=meta if round_family else None, round_family=round_family,
    ):
        return "duplicate"
    meta["official_sound"] = canonical
    return None

def get_campaign(slug: str) -> Optional[Dict]:
    """Get campaign metadata as a dict (matches old campaign.json format)."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return None
        return c.to_meta_dict()


def get_campaign_obj(slug: str) -> Optional[Campaign]:
    """Get the Campaign ORM object (for updates)."""
    with get_session() as s:
        return s.query(Campaign).filter_by(slug=slug).first()


def get_campaign_by_notion_page_id(page_id: str) -> Optional[Dict]:
    """Get campaign metadata by its Notion CRM page id, or None."""
    if not _notion_page_id_key(page_id):
        return None
    with get_session() as s:
        # Older rows may hold a padded or unhyphenated id; compare UUID identity.
        c = s.query(Campaign).filter(_notion_page_id_matches(page_id)).first()
        if not c:
            return None
        return c.to_meta_dict()


def link_campaign_notion_page(slug: str, page_id: str, expected: str) -> Optional[str]:
    """Link an existing campaign to its CRM page, if it is still linked to ``expected``.

    Returns None when linked, or why not: "missing" (no such campaign),
    "conflict" (its link is no longer ``expected``), "linked_elsewhere" (the
    page belongs to another campaign). One CRM page is one campaign.
    """
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).with_for_update().first()
        if not c:
            return "missing"
        if _notion_page_id_key(c.notion_page_id) != _notion_page_id_key(expected):
            return "conflict"
        owner = s.query(Campaign.slug).filter(_notion_page_id_matches(page_id), Campaign.slug != slug).first()
        if owner:
            return "linked_elsewhere"
        c.notion_page_id = normalize_notion_page_id(page_id)
        c.updated_at = datetime.now()
        try:
            s.commit()
        except IntegrityError:
            s.rollback()
            return "linked_elsewhere"
    return None


def save_campaign(slug: str, meta: Dict, *, expected_official_sound: Optional[str] = None,
                  create_only: bool = False, round_family: Optional[str] = None):
    """Create or update a campaign from a meta dict.

    ``create_only`` refuses an existing slug (``exists``) or a CRM page already
    linked to a campaign (``linked``), and reports a competing insert as
    ``exists`` instead of overwriting it.

    ``round_family`` (a base slug) lets the Notion intake path reuse a sound
    held by a campaign of that base slug's round family with the same
    artist+song (new round or new CRM page); every other caller keeps the
    strict one-sound-per-campaign guard.
    """
    with get_session() as s:
        candidate_url = _canonical_sound_url(meta.get("official_sound") or "")
        guarded_sound_write = candidate_url is not None and expected_official_sound is not None
        needs_lock = guarded_sound_write or create_only
        if needs_lock and s.bind and s.bind.dialect.name == "postgresql":
            s.execute(text("SELECT pg_advisory_xact_lock(hashtext('campaign-sound-url'))"))
        campaign_query = s.query(Campaign).filter_by(slug=slug)
        if needs_lock:
            campaign_query = campaign_query.with_for_update().populate_existing()
        c = campaign_query.first()
        if create_only:
            if c is not None:
                return "exists"
            page_id = meta.get("notion_page_id")
            if _notion_page_id_key(page_id) and s.query(Campaign.id).filter(_notion_page_id_matches(page_id)).first():
                return "linked"
        if not c:
            if guarded_sound_write:
                if expected_official_sound != "":
                    return "conflict"
                if _has_duplicate_campaign_sound_url(
                    s, candidate_url,
                    allow_round_sibling_for=meta if round_family else None,
                    round_family=round_family,
                ):
                    return "duplicate"
                meta["official_sound"] = candidate_url
            c = Campaign(slug=slug)
            s.add(c)
            # Captions are set when the campaign is created and after that
            # change only through the CRM refresh (update_campaign_fields).
            # A whole-campaign save carries whatever copy its caller loaded,
            # sometimes minutes earlier, and must not put that copy back over
            # captions the CRM has since changed.
            c.internal_captions = meta.get("internal_captions")
        else:
            result = _check_sound_url_write(
                s, c, meta, expected_official_sound,
                round_family=round_family,
            )
            if result:
                return result

        c.title = meta.get("title", "")
        c.name = meta.get("name", meta.get("title", ""))
        c.artist = meta.get("artist", "")
        c.song = meta.get("song", "")
        c.official_sound = meta.get("official_sound", "")
        c.sound_id = meta.get("sound_id", "")
        c.additional_sounds = meta.get("additional_sounds", [])
        c.cobrand_link = meta.get("cobrand_link", "")
        c.start_date = meta.get("start_date", "")
        if "end_date" in meta:
            c.end_date = meta["end_date"]
        if "end_date_auto" in meta:
            c.end_date_auto = bool(meta["end_date_auto"])
        c.budget = float(meta.get("budget", 0))
        c.platform = meta.get("platform", "tiktok")

        c.cobrand_share_url = meta.get("cobrand_share_url", c.cobrand_share_url or "")
        c.cobrand_upload_url = meta.get("cobrand_upload_url", c.cobrand_upload_url or "")
        c.cobrand_promotion_id = meta.get("cobrand_promotion_id", c.cobrand_promotion_id or "")
        c.cobrand_status = meta.get("cobrand_status", c.cobrand_status or "")
        c.tracker_campaign_id = meta.get("tracker_campaign_id", c.tracker_campaign_id)
        c.tracker_url = meta.get("tracker_url", c.tracker_url or "")
        c.source = meta.get("source", c.source or "manual")
        c.completion_status = meta.get("completion_status", c.completion_status or "none")
        # Use None instead of "" so the unique constraint allows multiple unset values
        raw_notion_id = meta.get("notion_page_id", c.notion_page_id)
        c.notion_page_id = normalize_notion_page_id(raw_notion_id) or None
        c.insta_sound = meta.get("insta_sound", c.insta_sound or "")
        c.tt_artist_label = meta.get("tt_artist_label", c.tt_artist_label or "")
        c.tt_track_name = meta.get("tt_track_name", c.tt_track_name or "")
        c.campaign_stage = meta.get("campaign_stage", c.campaign_stage or "")
        c.round = meta.get("round", c.round or "")
        c.label = meta.get("label", c.label or "")
        c.project_lead = meta.get("project_lead", c.project_lead or [])
        c.client_email = meta.get("client_email", c.client_email or "")
        c.platform_split = meta.get("platform_split", c.platform_split or {})
        c.content_types = meta.get("content_types", c.content_types or [])

        stats = meta.get("stats", {})
        c.total_views = int(stats.get("total_views", 0))
        c.total_likes = int(stats.get("total_likes", 0))
        last_scrape = stats.get("last_scrape", "")
        if last_scrape:
            try:
                c.last_scrape = datetime.fromisoformat(str(last_scrape))
            except (ValueError, TypeError):
                pass

        created_at = meta.get("created_at", "")
        if created_at and not c.created_at:
            try:
                c.created_at = datetime.fromisoformat(str(created_at))
            except (ValueError, TypeError):
                pass

        c.updated_at = datetime.now()
        if create_only:
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                return "exists"
        else:
            s.commit()
        return "updated" if guarded_sound_write else None


def set_unique_campaign_sound_url(slug: str, url: str, expected_url: str, sound_id: str) -> str:
    """CAS one canonical sound URL onto a campaign.

    Returns ``updated``, ``missing``, ``conflict``, or ``duplicate``. Postgres
    takes one transaction-scoped advisory lock so two simultaneous drop-ins
    cannot both pass the cross-row uniqueness check.
    """
    with get_session() as s:
        if s.bind and s.bind.dialect.name == "postgresql":
            s.execute(text("SELECT pg_advisory_xact_lock(hashtext('campaign-sound-url'))"))
        campaign = s.query(Campaign).filter_by(slug=slug).with_for_update().first()
        if campaign is None:
            return "missing"
        current = campaign.official_sound or ""
        if current != expected_url:
            return "conflict"
        for other in s.query(Campaign.slug, Campaign.official_sound).filter(Campaign.slug != slug):
            if _canonical_sound_url(other.official_sound or "") == url:
                return "duplicate"
        campaign.official_sound = url
        campaign.sound_id = sound_id
        campaign.updated_at = datetime.now()
        s.commit()
        return "updated"


def update_campaign_fields(slug: str, fields: Dict):
    """Update specific fields on a campaign by slug."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if c:
            for key, value in fields.items():
                if hasattr(c, key):
                    setattr(c, key, value)
            c.updated_at = datetime.now()
            s.commit()


def update_campaign_stats(slug: str, total_views: int, total_likes: int):
    """Update just the stats fields on a campaign."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if c:
            c.total_views = total_views
            c.total_likes = total_likes
            c.last_scrape = datetime.now()
            c.updated_at = datetime.now()
            s.commit()


def list_campaigns(exclude_completed: bool = False) -> List[Dict]:
    """List all campaigns, returning meta dicts.

    `exclude_completed=True` filters out campaigns whose completion_status
    is "completed". The cron, internal-creator attach, and slack-sounds
    poster pass this so they stop touching finished campaigns. Frontend
    list endpoints leave it False — the UI's Active/Finished tabs filter
    client-side and need both sets.
    """
    with get_session() as s:
        query = s.query(Campaign)
        if exclude_completed:
            query = query.filter(Campaign.completion_status != "completed")
        campaigns = query.all()
        return [c.to_meta_dict() for c in campaigns]


def list_campaigns_with_creators(
    *,
    with_matched_videos: bool = False,
    completion: Optional[str] = None,
    include_rate_quality: bool = False,
) -> List[Tuple[Dict, List[Dict], List[Dict]]]:
    """List campaigns with their creators (and optionally matched_videos)
    eagerly loaded.

    Replaces the per-campaign N+1 of calling `get_creators(slug)` (and
    optionally `get_matched_videos(slug)`) in a loop. Issues 2 queries
    when `with_matched_videos=False`, 3 when True — independent of the
    campaign count.

    `completion` pushes the active/finished split DOWN INTO THE QUERY:
      "active"   -> completion_status != 'completed'
      "finished" -> completion_status == 'completed'
      None       -> everything (the old behaviour)

    This matters a lot more than it looks. The campaigns list endpoint
    used to load every campaign, then filter to the active ones in
    Python — so the default page load dragged all ~285 completed
    campaigns and the ~15.7k matched_videos hanging off them out of
    Postgres, built a dict for each, and threw ~90% of it away. The
    selectinload for creators/matched_videos is driven by the campaign
    IDs this query returns, so filtering here shrinks the child fetches
    too. See CAMP-40 for the original N+1 pass.

    `include_rate_quality` adds a private `_total_rate_known` marker before
    `Creator.to_dict()` normalizes NULL rates for legacy API compatibility.

    Returns a list of (meta_dict, creators_list, matched_videos_list)
    tuples. When `with_matched_videos=False`, the third element is an
    empty list.
    """
    options = [selectinload(Campaign.creators)]
    if with_matched_videos:
        options.append(selectinload(Campaign.matched_videos))
    with get_session() as s:
        query = s.query(Campaign).options(*options)
        if completion == "active":
            query = query.filter(Campaign.completion_status != "completed")
        elif completion == "finished":
            query = query.filter(Campaign.completion_status == "completed")
        campaigns = query.all()
        return [
            (
                c.to_meta_dict(),
                [
                    ({**cr.to_dict(), "_total_rate_known": rate_is_known(cr.total_rate)}
                     if include_rate_quality else cr.to_dict())
                    for cr in c.creators
                ],
                [mv.to_dict() for mv in c.matched_videos] if with_matched_videos else [],
            )
            for c in campaigns
        ]


def campaign_exists(slug: str) -> bool:
    with get_session() as s:
        return s.query(Campaign).filter_by(slug=slug).count() > 0


def get_campaign_slugs() -> List[str]:
    """Every campaign slug, for round-number discovery."""
    with get_session() as s:
        return [slug for (slug,) in s.query(Campaign.slug).all()]


def get_campaign_id(slug: str) -> Optional[int]:
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        return c.id if c else None


# ── Creators ──────────────────────────────────────────────────────────

def get_creators(slug: str, *, include_rate_quality: bool = False) -> List[Dict]:
    """Get all creators for a campaign as a list of dicts."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return []
        return [
            ({**cr.to_dict(), "_total_rate_known": rate_is_known(cr.total_rate)}
             if include_rate_quality else cr.to_dict())
            for cr in c.creators
        ]


def save_creators(slug: str, creators_data: List[Dict]):
    """Replace all creators for a campaign."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).with_for_update().first()
        if not c:
            return

        # Invalidate the old booking in the same transaction as a removal or
        # rename. Re-adding the same account on the same day is a new deal.
        current = s.query(UGCOffer).filter_by(campaign_id=c.id, current_booking=True).with_for_update().all()
        if current:
            from collections import Counter
            active = Counter(
                ((item.get("username") or "").strip().lstrip("@").lower(),
                 item.get("platform", "tiktok"), item.get("added_date") or "")
                for item in creators_data if item.get("status") != "removed"
            )
            for offer in current:
                if active[(offer.username, offer.platform, offer.added_date)] != 1:
                    offer.current_booking = None
                    offer.token_digest = None

        # Delete existing creators
        s.query(Creator).filter_by(campaign_id=c.id).delete()

        # Insert new ones
        for cd in creators_data:
            cr = Creator(
                campaign_id=c.id,
                username=cd.get("username", ""),
                posts_owed=int(cd.get("posts_owed", 0) or 0),
                posts_done=int(cd.get("posts_done", 0) or 0),
                posts_matched=int(cd.get("posts_matched", 0) or 0),
                total_rate=float(cd.get("total_rate", 0) or 0),
                per_post_rate=float(cd.get("per_post_rate", 0) or 0),
                paypal_email=cd.get("paypal_email", ""),
                paid=cd.get("paid", "no"),
                payment_date=cd.get("payment_date", ""),
                platform=cd.get("platform", "tiktok"),
                added_date=cd.get("added_date", ""),
                status=cd.get("status", "active"),
                notes=cd.get("notes", ""),
                niches=cd.get("niches", []),
            )
            s.add(cr)

        s.commit()


# ── Matched Videos ────────────────────────────────────────────────────

def get_sound_pins() -> Dict[str, set]:
    """Sound id -> the campaign slugs allowed to hold it (see ``SoundPin``)."""
    with get_session() as s:
        pins: Dict[str, set] = {}
        for sound_id, slug in s.query(SoundPin.sound_id, SoundPin.slug).all():
            pins.setdefault(sound_id, set()).add(slug)
        return pins


def get_matched_videos(slug: str) -> List[Dict]:
    """Get all matched videos for a campaign."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return []
        videos = s.query(MatchedVideo).filter_by(campaign_id=c.id)\
            .order_by(desc(MatchedVideo.upload_date)).all()
        return [v.to_dict() for v in videos]


def save_matched_videos(slug: str, videos: List[Dict]):
    """Save matched videos, deduplicating by URL."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return

        # Get existing URLs
        existing = {v.url for v in s.query(MatchedVideo).filter_by(campaign_id=c.id).all()}

        seen = set(existing)
        for vd in videos:
            url = vd.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)

            mv = MatchedVideo(
                campaign_id=c.id,
                url=url,
                song=vd.get("song", ""),
                artist=vd.get("artist", ""),
                account=vd.get("account", ""),
                views=int(vd.get("views", 0) or 0),
                likes=int(vd.get("likes", 0) or 0),
                upload_date=vd.get("upload_date", ""),
                timestamp=str(vd.get("timestamp", "")),
                music_id=vd.get("music_id", ""),
                platform=vd.get("platform", "tiktok"),
                extracted_sound_id=vd.get("extracted_sound_id", ""),
                extracted_song_title=vd.get("extracted_song_title", ""),
            )
            s.add(mv)

        s.commit()


def replace_matched_videos(slug: str, videos: List[Dict]):
    """Upsert matched videos for a campaign by URL.

    NOTE: This used to do a full delete + reinsert, which destroyed
    `tracked_at` and other tracking-workflow state on every cron run.
    Now it upserts by URL — existing rows get stat updates and keep
    their tracked_at, while new URLs are inserted with first_seen_at=NOW().

    URLs in the existing matched_videos table that are NOT in the new
    `videos` list are LEFT ALONE — they continue to exist (so the human's
    tracking history doesn't get wiped if the scraper temporarily fails).
    """
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return

        # Index existing rows by URL
        existing_rows = s.query(MatchedVideo).filter_by(campaign_id=c.id).all()
        existing_by_url = {row.url: row for row in existing_rows}

        seen = set()
        now = datetime.now()
        for vd in videos:
            url = vd.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)

            row = existing_by_url.get(url)
            if row is not None:
                # UPDATE — refresh stats + match metadata, preserve tracked_at
                row.song = vd.get("song", row.song)
                row.artist = vd.get("artist", row.artist)
                row.account = vd.get("account", row.account)
                # FAILURES #9: views and likes only grow on TikTok/IG. A read
                # that came back 0 or partial must never lower a stored count,
                # whichever caller wrote it.
                row.views = max(int(row.views or 0), int(vd.get("views") or 0))
                row.likes = max(int(row.likes or 0), int(vd.get("likes") or 0))
                row.upload_date = vd.get("upload_date", row.upload_date)
                row.timestamp = str(vd.get("timestamp", row.timestamp))
                if vd.get("music_id"):
                    row.music_id = vd.get("music_id")
                if vd.get("extracted_sound_id"):
                    row.extracted_sound_id = vd.get("extracted_sound_id")
                if vd.get("extracted_song_title"):
                    row.extracted_song_title = vd.get("extracted_song_title")
                if vd.get("match_strategy"):
                    row.match_strategy = vd.get("match_strategy")

                # If the cron determined this video is now in Cobrand and the
                # row hasn't been marked tracked yet, auto-mark it. Don't
                # overwrite a human's existing tracked_at (preserves audit).
                incoming_tracked = vd.get("tracked_at")
                if incoming_tracked and row.tracked_at is None:
                    if isinstance(incoming_tracked, str):
                        try:
                            row.tracked_at = datetime.fromisoformat(incoming_tracked)
                        except Exception:
                            pass
                    elif isinstance(incoming_tracked, datetime):
                        row.tracked_at = incoming_tracked
                    if vd.get("tracked_by") and not row.tracked_by:
                        row.tracked_by = vd.get("tracked_by")
            else:
                # INSERT new — honor incoming tracked_at if the cron already
                # determined this video is in Cobrand (cross-check at scrape
                # time means the row never enters the Scrape Tasks queue).
                incoming_tracked = vd.get("tracked_at")
                if isinstance(incoming_tracked, str) and incoming_tracked:
                    try:
                        tracked_at_val = datetime.fromisoformat(incoming_tracked)
                    except Exception:
                        tracked_at_val = None
                elif isinstance(incoming_tracked, datetime):
                    tracked_at_val = incoming_tracked
                else:
                    tracked_at_val = None

                mv = MatchedVideo(
                    campaign_id=c.id,
                    url=url,
                    song=vd.get("song", ""),
                    artist=vd.get("artist", ""),
                    account=vd.get("account", ""),
                    views=int(vd.get("views", 0) or 0),
                    likes=int(vd.get("likes", 0) or 0),
                    upload_date=vd.get("upload_date", ""),
                    timestamp=str(vd.get("timestamp", "")),
                    music_id=vd.get("music_id", ""),
                    platform=vd.get("platform", "tiktok"),
                    extracted_sound_id=vd.get("extracted_sound_id", ""),
                    extracted_song_title=vd.get("extracted_song_title", ""),
                    match_strategy=vd.get("match_strategy", ""),
                    first_seen_at=now,
                    tracked_at=tracked_at_val,
                    tracked_by=vd.get("tracked_by", ""),
                )
                s.add(mv)

        s.commit()


# ── Scrape Logs ───────────────────────────────────────────────────────

def get_scrape_log(slug: str) -> Dict:
    """Get the latest scrape log for a campaign."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return {}
        log = s.query(ScrapeLog).filter_by(campaign_id=c.id)\
            .order_by(desc(ScrapeLog.last_scrape)).first()
        if not log:
            return {}
        return {
            "last_scrape": log.last_scrape.isoformat() if log.last_scrape else "",
            "accounts_scraped": log.accounts_scraped,
            "videos_checked": log.videos_checked,
            "new_matches": log.new_matches,
            "total_matches": log.total_matches,
        }


def get_latest_scrape_times_for_campaigns(slugs: List[str]) -> Dict[str, str]:
    """Read the latest scrape timestamp for each requested campaign in one query."""
    if not slugs:
        return {}
    with get_session() as s:
        rows = (
            s.query(Campaign.slug, func.max(ScrapeLog.last_scrape))
            .join(ScrapeLog, ScrapeLog.campaign_id == Campaign.id)
            .filter(Campaign.slug.in_(slugs))
            .group_by(Campaign.slug)
            .all()
        )
    return {slug: last_scrape.isoformat() for slug, last_scrape in rows if last_scrape}


def save_scrape_log(slug: str, log_data: Dict):
    """Save a scrape log entry."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if not c:
            return

        log = ScrapeLog(
            campaign_id=c.id,
            last_scrape=datetime.now(),
            accounts_scraped=int(log_data.get("accounts_scraped", 0)),
            videos_checked=int(log_data.get("videos_checked", 0)),
            new_matches=int(log_data.get("new_matches", 0)),
            total_matches=int(log_data.get("total_matches", 0)),
        )
        s.add(log)
        s.commit()


# ── PayPal Memory ─────────────────────────────────────────────────────

def get_paypal(username: str) -> str:
    """Look up a PayPal email by username."""
    with get_session() as s:
        p = s.query(PaypalMemory).filter_by(username=username.lower()).first()
        return p.email if p else ""


def save_paypal(username: str, email: str):
    """Save or update a PayPal email for a username."""
    if not username or not email:
        return
    with get_session() as s:
        p = s.query(PaypalMemory).filter_by(username=username.lower()).first()
        if p:
            p.email = email
        else:
            s.add(PaypalMemory(username=username.lower(), email=email))
        s.commit()


def get_all_paypal() -> Dict[str, str]:
    """Get the full paypal memory as a dict."""
    with get_session() as s:
        return {p.username: p.email for p in s.query(PaypalMemory).all()}


# ── Rate Memory ───────────────────────────────────────────────────────

def get_last_rate(username: str, platform: Optional[str] = None) -> Optional[Dict]:
    """The most recent booking with a real rate for this username, or None.

    Derived from the creators table rather than a separate memory table, so an
    edited rate is remembered too. Ordered by added_date — save_creators
    deletes and re-inserts a campaign's rows, so ids don't track booking order.
    An explicit platform restricts rate evidence to that platform; omitted
    platforms preserve the legacy most-recent booking across all platforms.
    """
    selected_platform = str(platform).strip().lower() if platform is not None else None
    if selected_platform is not None and selected_platform not in {"tiktok", "instagram"}:
        raise ValueError("platform must be tiktok or instagram")
    if not username:
        return None
    name = username.strip().lstrip("@").strip().lower()
    if not name:
        return None
    with get_session() as s:
        whitespace = " \t\n\r\v\f"
        stored_name = func.lower(func.trim(func.ltrim(func.trim(Creator.username, whitespace), "@"), whitespace))
        stored_platform = func.lower(func.coalesce(func.nullif(func.trim(Creator.platform), ""), "tiktok"))
        query = (
            s.query(Creator, Campaign.title)
            .join(Campaign, Creator.campaign_id == Campaign.id)
            .filter(stored_name == name)
            .filter(Creator.total_rate > 0)
            .filter(Creator.status != "removed")
        )
        if selected_platform is not None:
            query = query.filter(stored_platform == selected_platform)
        row = query.order_by(desc(Creator.added_date), desc(Creator.id)).first()
        if not row:
            return None
        cr, title = row
        return {
            "total_rate": cr.total_rate,
            "posts_owed": cr.posts_owed or 0,
            "campaign": title or "",
            "added_date": cr.added_date or "",
            "platform": str(cr.platform or "tiktok").strip().lower() or "tiktok",
        }


# ── Inbox ─────────────────────────────────────────────────────────────

def get_inbox(status: Optional[str] = None) -> List[Dict]:
    """Get inbox items, optionally filtered by status."""
    with get_session() as s:
        query = s.query(InboxItem).order_by(desc(InboxItem.created_at))
        if status and status != "all":
            query = query.filter_by(status=status)
        return [i.to_dict() for i in query.all()]


def save_inbox_item(item_data: Dict):
    """Create a new inbox item."""
    with get_session() as s:
        item = InboxItem(
            id=item_data["id"],
            created_at=datetime.fromisoformat(item_data.get("created_at", datetime.now().isoformat())),
            status=item_data.get("status", "pending"),
            source=item_data.get("source", "slack"),
            raw_message=item_data.get("raw_message", ""),
            campaign_name=item_data.get("campaign_name", ""),
            campaign_slug=item_data.get("campaign_slug", ""),
            campaign_suggested=item_data.get("campaign_suggested", False),
            creators=item_data.get("creators", []),
            notes=item_data.get("notes", ""),
        )
        s.add(item)
        s.commit()


def update_inbox_item(item_id: str, updates: Dict):
    """Update fields on an inbox item."""
    with get_session() as s:
        item = s.query(InboxItem).filter_by(id=item_id).first()
        if not item:
            return False

        for key, val in updates.items():
            if hasattr(item, key):
                setattr(item, key, val)

        s.commit()
        return True


def get_inbox_item(item_id: str) -> Optional[Dict]:
    """Get a single inbox item."""
    with get_session() as s:
        item = s.query(InboxItem).filter_by(id=item_id).first()
        return item.to_dict() if item else None


# ── Internal Creators ─────────────────────────────────────────────────

def get_internal_creators() -> List[str]:
    """Get all internal creator usernames."""
    with get_session() as s:
        return sorted([ic.username for ic in s.query(InternalCreator).all()])


def save_internal_creators(usernames: List[str]):
    """Replace the full list of internal creators."""
    with get_session() as s:
        s.query(InternalCreator).delete()
        for u in sorted(set(usernames)):
            s.add(InternalCreator(username=u))
        s.commit()


def add_internal_creators(usernames: List[str]) -> List[str]:
    """Add new internal creators, returning list of actually added ones."""
    with get_session() as s:
        existing = {ic.username.lower() for ic in s.query(InternalCreator).all()}
        added = []
        for u in usernames:
            u = u.strip().lstrip("@").strip()
            if u and u.lower() not in existing:
                s.add(InternalCreator(username=u))
                existing.add(u.lower())
                added.append(u)
        s.commit()
        return added


def remove_internal_creator(username: str):
    """Remove an internal creator."""
    with get_session() as s:
        s.query(InternalCreator).filter(
            InternalCreator.username.ilike(username)
        ).delete(synchronize_session=False)
        s.commit()


# ── Internal Video Cache ──────────────────────────────────────────────

def get_internal_cache(username: str) -> List[Dict]:
    """Get cached videos for an internal creator."""
    with get_session() as s:
        videos = s.query(InternalVideoCache)\
            .filter_by(username=username.lower())\
            .all()
        return [v.to_dict() for v in videos]


def merge_internal_cache(username: str, new_videos: List[Dict]) -> List[Dict]:
    """Merge new videos into cache, dedupe by URL, prune >30 days old.

    For each newly-inserted video, also writes one
    `InternalVideoGroupAttribution` row per group the account currently
    belongs to. This snapshots group membership at scrape time so later
    re-tagging of the account does not rewrite historical attribution
    (RTA-13).
    """
    cutoff = datetime.now() - timedelta(days=30)
    uname = username.lower()

    with get_session() as s:
        # Prune old entries
        s.query(InternalVideoCache).filter(
            InternalVideoCache.username == uname,
            InternalVideoCache.cached_at < cutoff,
        ).delete(synchronize_session=False)

        # Existing rows by URL — keep the objects so we can REFRESH their stats
        # (sweep #5 fix: previously only new URLs were inserted and existing
        # rows were never updated, so an internal video's views/likes were
        # frozen at first-scrape value forever — internal song-discovery /
        # reporting off this cache showed stale numbers). Refresh with max()
        # since views/likes are monotonic, same rule as merge_matched_videos.
        existing_by_url = {v.url: v for v in
                           s.query(InternalVideoCache).filter_by(username=uname).all()}

        new_rows: List[InternalVideoCache] = []
        for vd in new_videos:
            url = vd.get("url", "")
            if not url:
                continue
            fresh_views = int(vd.get("views", 0) or 0)
            fresh_likes = int(vd.get("likes", 0) or 0)
            if url in existing_by_url:
                row = existing_by_url[url]
                row.views = max(int(row.views or 0), fresh_views)
                row.likes = max(int(row.likes or 0), fresh_likes)
                row.cached_at = datetime.now()
            else:
                row = InternalVideoCache(
                    username=uname,
                    url=url,
                    song=vd.get("song", ""),
                    artist=vd.get("artist", ""),
                    account=vd.get("account", ""),
                    views=fresh_views,
                    likes=fresh_likes,
                    upload_date=vd.get("upload_date", ""),
                    timestamp=str(vd.get("timestamp", "")),
                    cached_at=datetime.now(),
                )
                s.add(row)
                new_rows.append(row)
                existing_by_url[url] = row

        # Flush so new_rows get their PK ids before we write attribution.
        if new_rows:
            s.flush()

            # Resolve the account's CURRENT group memberships once.
            group_ids = [
                gid
                for (gid,) in s.query(InternalCreatorGroupMember.group_id)
                .filter(func.lower(InternalCreatorGroupMember.username) == uname)
                .all()
            ]

            if group_ids:
                # One attribution row per (new video × current group).
                # Idempotent: dedup against any existing rows by the
                # (video_id, group_id) unique constraint.
                existing_pairs = set()
                new_video_ids = [r.id for r in new_rows]
                if new_video_ids:
                    existing_pairs = {
                        (vid, gid)
                        for (vid, gid) in s.query(
                            InternalVideoGroupAttribution.video_id,
                            InternalVideoGroupAttribution.group_id,
                        ).filter(
                            InternalVideoGroupAttribution.video_id.in_(new_video_ids)
                        ).all()
                    }
                for row in new_rows:
                    for gid in group_ids:
                        if (row.id, gid) in existing_pairs:
                            continue
                        s.add(InternalVideoGroupAttribution(
                            video_id=row.id,
                            group_id=gid,
                        ))

        s.commit()

        # Return all current cached videos
        all_cached = s.query(InternalVideoCache).filter_by(username=uname).all()
        return [v.to_dict() for v in all_cached]


# ── Internal Scrape Results ───────────────────────────────────────────

def get_internal_results() -> Dict:
    """Get the latest internal scrape results."""
    with get_session() as s:
        result = s.query(InternalScrapeResult)\
            .order_by(desc(InternalScrapeResult.scraped_at)).first()
        if not result:
            return {}
        return {
            "scraped_at": result.scraped_at.isoformat() if result.scraped_at else "",
            "hours": result.hours,
            "start_dt": result.start_dt.isoformat() if result.start_dt else "",
            "end_dt": result.end_dt.isoformat() if result.end_dt else "",
            "accounts_total": result.accounts_total,
            "accounts_successful": result.accounts_successful,
            "accounts_failed": result.accounts_failed,
            "total_videos": result.total_videos,
            "total_videos_unfiltered": result.total_videos_unfiltered,
            "unique_songs": result.unique_songs,
            "songs": [
                {
                    "key": s.get("key", ""),
                    "song": s.get("song", ""),
                    "artist": s.get("artist", ""),
                    "total_views": s.get("total_views", sum(v.get("views", 0) for v in s.get("videos", []))),
                    "total_likes": s.get("total_likes", sum(v.get("likes", 0) for v in s.get("videos", []))),
                    "accounts": s.get("accounts", sorted(set(v.get("account", "") for v in s.get("videos", [])))),
                    "videos": s.get("videos", []),
                }
                for s in (result.songs or [])
            ],
        }


def save_internal_results(data: Dict):
    """Save internal scrape results."""
    with get_session() as s:
        result = InternalScrapeResult(
            scraped_at=datetime.now(EST).replace(tzinfo=None),
            hours=data.get("hours", 48),
            start_dt=datetime.fromisoformat(data["start_dt"]) if data.get("start_dt") else None,
            end_dt=datetime.fromisoformat(data["end_dt"]) if data.get("end_dt") else None,
            accounts_total=data.get("accounts_total", 0),
            accounts_successful=data.get("accounts_successful", 0),
            accounts_failed=data.get("accounts_failed", 0),
            total_videos=data.get("total_videos", 0),
            total_videos_unfiltered=data.get("total_videos_unfiltered", 0),
            unique_songs=data.get("unique_songs", 0),
            songs=data.get("songs", []),
        )
        s.add(result)
        s.commit()


# ── Cobrand Cache ─────────────────────────────────────────────────────

def update_cobrand_cache(slug: str, stats: dict):
    """Update cached Cobrand stats for a campaign."""
    with get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).first()
        if c:
            c.cobrand_promotion_id = stats.get("promotion_id", "")
            c.cobrand_live_submissions = stats.get("live_submission_count", 0)
            c.cobrand_comments = stats.get("comment_count", 0)
            c.cobrand_status = stats.get("status", "")
            c.cobrand_last_sync = datetime.now()
            s.commit()


# ── Notion Sync ───────────────────────────────────────────────────────

def get_campaign_notion_links(*, active_only: bool = False) -> List[Dict]:
    """(slug, notion_page_id, content_types, internal_captions) for every
    campaign imported from Notion.

    Drives the CRM refresh: these are the campaigns whose CRM row exists and
    whose content_types and internal_captions should track it.
    """
    with get_session() as s:
        query = s.query(
            Campaign.slug, Campaign.notion_page_id, Campaign.content_types,
            Campaign.internal_captions,
        ).filter(
            Campaign.notion_page_id.isnot(None),
            Campaign.notion_page_id != "",
        )
        if active_only:
            query = query.filter(Campaign.completion_status.in_(["none", "booked"]))
        rows = query.order_by(Campaign.slug).all()
        return [
            {"slug": slug, "notion_page_id": page_id, "content_types": content_types or [],
             "internal_captions": internal_captions}
            for slug, page_id, content_types, internal_captions in rows
        ]


def list_campaign_captions() -> List[Dict]:
    """Every active campaign whose CRM captions have been read, with its sound.

    The posting control plane attaches these lines to the campaign's TikTok
    sound. A campaign whose CRM row has never been read (NULL) is left out,
    so "not read yet" is never mistaken for "no captions". Finished campaigns
    are left out too: the refresh no longer follows their CRM rows, so their
    stored captions could never be corrected from the CRM again.
    """
    with get_session() as s:
        rows = s.query(
            Campaign.slug, Campaign.sound_id, Campaign.official_sound,
            Campaign.internal_captions,
        ).filter(
            Campaign.internal_captions.isnot(None),
            Campaign.completion_status.in_(["none", "booked"]),
        ).order_by(Campaign.slug).all()
        return [
            {"slug": slug, "sound_id": sound_id or "", "official_sound": official_sound or "",
             "internal_captions": internal_captions}
            for slug, sound_id, official_sound, internal_captions in rows
        ]


def get_synced_notion_ids() -> set:
    """Get all Notion page IDs that have already been synced."""
    with get_session() as s:
        results = s.query(Campaign.notion_page_id).filter(
            Campaign.notion_page_id.isnot(None),
            Campaign.notion_page_id != "",
        ).all()
        return {r[0] for r in results}


# ── Cron Logs ────────────────────────────────────────────────────────

def create_cron_log(job_type: str, status: str = "running") -> int:
    """Create a run log or a queued manual-request receipt."""
    if status not in ("running", "queued"):
        raise ValueError("invalid initial cron status")
    with get_session() as s:
        log = CronLog(
            job_type=job_type,
            status=status,
            started_at=datetime.now(EST).replace(tzinfo=None),
        )
        s.add(log)
        s.commit()
        return log.id


def transition_cron_log(log_id: int, expected: str, status: str, summary: dict | None = None) -> bool:
    """Atomic receipt transition; a reaped request stays dead."""
    values = {"status": status}
    if status in ("completed", "failed", "skipped", "delegated", "unknown"):
        values["finished_at"] = datetime.now(EST).replace(tzinfo=None)
    if summary is not None:
        values["summary"] = summary
    with get_session() as s:
        changed = (
            s.query(CronLog)
            .filter(CronLog.id == log_id, CronLog.status == expected)
            .update(values, synchronize_session=False)
        )
        s.commit()
        return bool(changed)


def bind_cron_log_to_scrape_lease(log_id: int, job_type: str,
                                  lease: _ScrapeJobLease) -> bool:
    """Bind a queued receipt to the exact session holding its job lease."""
    lease.assert_held()
    owner = None
    if lease.backend_pid is not None:
        if not lease.backend_start:
            raise ScrapeJobLockLost("scrape job lock session identity unavailable")
        owner = {"pid": lease.backend_pid, "backend_start": lease.backend_start}
    with get_session() as s:
        row = s.query(CronLog).filter_by(id=log_id, job_type=job_type, status="queued").first()
        if row is None:
            return False
        if owner is not None:
            row.summary = {**(row.summary or {}), "_scrape_lock_owner": owner}
        s.commit()
    lease.bound_log = (log_id, job_type)
    return True


def _rebind_cron_log_owner(log_id: int, job_type: str, old: dict, new: dict) -> None:
    """After the lease moves sessions, its receipt names the new owner, so the
    orphan reaper keeps treating the run as live. Best effort."""
    try:
        with get_session() as s:
            row = s.query(CronLog).filter_by(id=log_id, job_type=job_type).first()
            if row is not None and (row.summary or {}).get("_scrape_lock_owner") == old:
                row.summary = {**(row.summary or {}), "_scrape_lock_owner": new}
                s.commit()
    except Exception as exc:
        __import__("logging").getLogger(__name__).warning("scrape lease: receipt owner not moved (%s)", type(exc).__name__)


def active_cron_log_id(job_type: str) -> Optional[int]:
    """Offer a current run ID only when there is exactly one recent candidate."""
    cutoff = datetime.now(EST).replace(tzinfo=None) - timedelta(minutes=30)
    with get_session() as s:
        rows = (
            s.query(CronLog.id)
            .filter(CronLog.job_type == job_type,
                    CronLog.status == "running",
                    CronLog.started_at >= cutoff)
            .order_by(desc(CronLog.started_at))
            .limit(2).all()
        )
        return rows[0][0] if len(rows) == 1 else None


def finish_cron_log(log_id: int, status: str, summary: dict):
    """Mark a cron log as completed or failed with summary data."""
    with get_session() as s:
        log = s.query(CronLog).filter_by(id=log_id).first()
        if log:
            log.status = status
            log.finished_at = datetime.now(EST).replace(tzinfo=None)
            log.summary = summary
            s.commit()


def get_cron_logs(limit: int = 20, offset: int = 0, job_type_prefix: Optional[str] = None) -> List[Dict]:
    """Get paginated cron log history, newest first (optionally one job type)."""
    with get_session() as s:
        query = s.query(CronLog)
        if job_type_prefix:
            query = query.filter(CronLog.job_type.startswith(job_type_prefix, autoescape=True))
        logs = query.order_by(desc(CronLog.started_at)).offset(offset).limit(limit).all()
        return [_public_cron_log(l) for l in logs]


def _public_cron_log(log: CronLog) -> Dict:
    """Keep internal lease identity out of the unauthenticated cron log API."""
    result = log.to_dict()
    result["summary"] = dict(result["summary"])
    result["summary"].pop("_scrape_lock_owner", None)
    return result


def get_cron_log_by_id(log_id: int) -> Optional[Dict]:
    """Get a single cron log entry by ID."""
    with get_session() as s:
        log = s.query(CronLog).filter_by(id=log_id).first()
        return _public_cron_log(log) if log else None


def reap_orphaned_cron_logs(threshold_minutes: int = 30) -> List[int]:
    """Close stale cron receipts without replaying effects.

    A queued job with no live lock failed before work; a running job with no
    live lock lost its worker. A local dispatching receipt is ambiguous because
    its node POST may already have happened, so it becomes unknown.
    """
    threshold = datetime.now(EST).replace(tzinfo=None) - timedelta(
        minutes=threshold_minutes,
    )
    reaped: List[int] = []
    with get_session() as s:
        stale = (
            s.query(CronLog)
            .filter(CronLog.status.in_(("running", "queued", "dispatching")),
                    CronLog.started_at < threshold)
            .with_for_update()
            .all()
        )
        # A scrape waiting for shared capacity can remain queued, and a long
        # scrape can remain running. Preserve only its exact lease owner.
        # Legacy unbound receipts survive up to one day while no bound receipt
        # identifies the current lock, allowing a pre-deployment job to finish
        # without letting an unrelated lock preserve an orphan indefinitely.
        legacy_cutoff = datetime.now(EST).replace(tzinfo=None) - timedelta(hours=24)
        job_types = {row.job_type for row in stale if row.status in ("queued", "running")
                     and row.job_type in ("campaign_refresh", "internal_scrape")}
        lock_owners = {job: scrape_job_lock_owner(job) for job in job_types}
        identified_types = set()
        if any(lock_owners.values()):
            open_rows = s.query(CronLog).filter(
                CronLog.job_type.in_(job_types),
                CronLog.status.in_(("queued", "running")),
            ).all()
            identified_types = {
                row.job_type for row in open_rows
                if lock_owners.get(row.job_type) is not None
                and (row.summary or {}).get("_scrape_lock_owner") == lock_owners[row.job_type]
            }
        for row in stale:
            if row.status in ("queued", "running"):
                owner = lock_owners.get(row.job_type)
                receipt_owner = (row.summary or {}).get("_scrape_lock_owner")
                if owner is not None and (receipt_owner == owner or
                        (receipt_owner is None and row.job_type not in identified_types
                         and row.started_at >= legacy_cutoff)):
                    continue
            old_status = row.status
            row.status = "unknown" if old_status == "dispatching" else "failed"
            row.finished_at = datetime.now(EST).replace(tzinfo=None)
            row.summary = {
                "error": (
                    "orphaned: queued request never started" if old_status == "queued"
                    else "orphaned: local dispatch may have reached node; reconcile before retry"
                    if old_status == "dispatching"
                    else "orphaned: worker recycle killed the daemon thread"
                ),
                "threshold_minutes": threshold_minutes,
            }
            reaped.append(row.id)
        if reaped:
            s.commit()
    return reaped


# ── Network Creators ─────────────────────────────────────────────────

def get_network_creators() -> List[Dict]:
    """Get all creators in the network roster."""
    with get_session() as s:
        creators = s.query(NetworkCreator).order_by(NetworkCreator.username).all()
        return [c.to_dict() for c in creators]


def _network_creator_username(username: str) -> str:
    """Normalize a handle the way ``add_network_creator`` stores it."""
    return (username or "").strip().lstrip("@").lower()


class NetworkInputError(ValueError):
    """A network or outreach payload failed validation.

    The message is fixed text that is safe to return to API callers; it never
    echoes the rejected value.
    """


_MAX_POSTS = 2_147_483_647  # largest value the INTEGER columns can hold


def _clean_handle(value) -> str:
    """Return the normalized handle, or raise if it is not a nonempty string."""
    if not isinstance(value, str):
        raise NetworkInputError("username must be a nonempty string")
    handle = _network_creator_username(value)
    if not handle:
        raise NetworkInputError("username must not be empty")
    if len(handle) > 255:
        raise NetworkInputError("username must be at most 255 characters")
    return handle


def _clean_money(value) -> float:
    """Finite, nonnegative amount with at most two decimal places.

    Booleans and numeric strings are rejected. Sub-cent digits are rejected
    rather than rounded, so the stored quote is the quote the caller sent.
    """
    error = "rate must be a finite number of zero or more with at most two decimal places"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NetworkInputError(error)
    try:
        amount = Decimal(str(value))
        number = float(amount)
    except (InvalidOperation, OverflowError, ValueError):
        raise NetworkInputError(error)
    if not amount.is_finite() or not math.isfinite(number) or amount < 0:
        raise NetworkInputError(error)
    exponent = amount.as_tuple().exponent
    if exponent < -2 and amount != amount.quantize(Decimal("0.01")):
        raise NetworkInputError(error)
    return number


def _clean_posts(value) -> int:
    """Positive integer post count; integral floats such as 2.0 are accepted."""
    error = "posts must be a whole number of one or more"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NetworkInputError(error)
    if isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise NetworkInputError(error)
        value = int(value)
    if not 1 <= value <= _MAX_POSTS:
        raise NetworkInputError(error)
    return value


def _clean_text(value, field: str) -> str:
    if not isinstance(value, str):
        raise NetworkInputError(f"{field} must be a string")
    return value


def _clean_platform(value) -> str:
    platform = _clean_text(value, "platform").strip().lower()
    if not platform:
        raise NetworkInputError("platform must not be empty")
    return platform


def _clean_niches(value) -> list:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise NetworkInputError("niches must be a list of strings")
    return list(value)


def _validate_network_fields(data, *, full: bool) -> Dict:
    """Validate a network creator payload and return the values to store.

    ``full`` fills defaults for absent fields (create); otherwise only the
    fields present are returned (update). Unknown fields are ignored.
    """
    if not isinstance(data, dict):
        raise NetworkInputError("request body must be an object")
    cleaners = {
        "username": _clean_handle,
        "platform": _clean_platform,
        "default_rate": _clean_money,
        "default_posts": _clean_posts,
        "paypal_email": lambda v: _clean_text(v, "paypal_email"),
        "manychat_subscriber_id": lambda v: _clean_text(v, "manychat_subscriber_id"),
        "niches": _clean_niches,
        "notes": lambda v: _clean_text(v, "notes"),
    }
    defaults = {
        "platform": "tiktok", "default_rate": 0.0, "default_posts": 1,
        "paypal_email": "", "manychat_subscriber_id": "", "niches": [], "notes": "",
    }
    out = {}
    for field, clean in cleaners.items():
        if field in data:
            out[field] = clean(data[field])
        elif full:
            if field == "username":
                raise NetworkInputError("username is required")
            out[field] = defaults[field]
    return out


def get_network_creator(username: str) -> Optional[Dict]:
    """Get a single network creator by username.

    Handles are compared as literal, case-insensitive identity. ``_`` and
    ``%`` are ordinary handle characters, never LIKE wildcards.
    """
    with get_session() as s:
        c = s.query(NetworkCreator).filter(
            func.lower(NetworkCreator.username) == _network_creator_username(username)
        ).first()
        return c.to_dict() if c else None


def add_network_creator(data: Dict) -> Dict:
    """Add a creator to the network. Returns the created record.

    Raises ``NetworkInputError`` before any write when the payload is invalid.
    """
    values = _validate_network_fields(data, full=True)
    with get_session() as s:
        c = NetworkCreator(**values, added_at=datetime.now())
        s.add(c)
        s.commit()
        s.refresh(c)
        return c.to_dict()


def update_network_creator(username: str, data: Dict) -> Optional[Dict]:
    """Update a network creator's fields.

    Raises ``NetworkInputError`` before any write when the payload is invalid.
    """
    values = _validate_network_fields(data, full=False)
    with get_session() as s:
        c = s.query(NetworkCreator).filter(
            func.lower(NetworkCreator.username) == _network_creator_username(username)
        ).first()
        if not c:
            return None
        for key, val in values.items():
            setattr(c, key, val)
        s.commit()
        s.refresh(c)
        return c.to_dict()


def remove_network_creator(username: str) -> bool:
    """Remove one creator from the network by exact handle."""
    with get_session() as s:
        count = s.query(NetworkCreator).filter(
            func.lower(NetworkCreator.username) == _network_creator_username(username)
        ).delete(synchronize_session=False)
        s.commit()
        return count > 0


# ── Outreach Messages ────────────────────────────────────────────────

def get_outreach_messages(campaign_id: int) -> List[Dict]:
    """Get all outreach messages for a campaign."""
    with get_session() as s:
        msgs = s.query(OutreachMessage).filter_by(campaign_id=campaign_id)\
            .order_by(OutreachMessage.id).all()
        return [m.to_dict() for m in msgs]


def get_outreach_message(campaign_id: int, username: str) -> Optional[Dict]:
    """Get a single outreach message."""
    with get_session() as s:
        m = s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username.lower()
        ).first()
        return m.to_dict() if m else None


def add_outreach_messages(campaign_id: int, creators: List[Dict]) -> List[Dict]:
    """Add draft outreach messages for a list of creators.

    The whole batch is validated before anything is written, so one bad entry
    rejects the batch with ``NetworkInputError`` and stores nothing.
    """
    if not isinstance(creators, list):
        raise NetworkInputError("creators must be a list")
    cleaned = []
    for cr in creators:
        if not isinstance(cr, dict):
            raise NetworkInputError("each creator must be an object")
        cleaned.append({
            "username": _clean_handle(cr.get("username")),
            "platform": (
                "tiktok" if cr.get("platform") is None or cr["platform"] == "" or (
                    isinstance(cr["platform"], str) and not cr["platform"].strip())
                else _clean_platform(cr["platform"])
            ),
            "rate": _clean_money(cr["rate"]) if "rate" in cr else 0.0,
            "posts": _clean_posts(cr["posts"]) if "posts" in cr else 1,
        })
    added = []
    with get_session() as s:
        for cr in cleaned:
            username = cr["username"]
            existing = s.query(OutreachMessage).filter_by(
                campaign_id=campaign_id, username=username
            ).first()
            if existing:
                continue
            m = OutreachMessage(
                campaign_id=campaign_id,
                username=username,
                platform=cr["platform"],
                rate_offered=cr["rate"],
                posts_offered=cr["posts"],
                status="draft",
            )
            s.add(m)
            added.append(m)
        s.commit()
        return [m.to_dict() for m in added]


def remove_outreach_message(campaign_id: int, username: str) -> bool:
    """Remove a draft outreach message."""
    with get_session() as s:
        count = s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username.lower(), status="draft"
        ).delete(synchronize_session=False)
        s.commit()
        return count > 0


def update_outreach_message(campaign_id: int, username: str, updates: Dict) -> Optional[Dict]:
    """Update an outreach message."""
    with get_session() as s:
        m = s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username.lower()
        ).first()
        if not m:
            return None
        for key, val in updates.items():
            if hasattr(m, key) and key not in ("id", "campaign_id"):
                setattr(m, key, val)
        s.commit()
        s.refresh(m)
        return m.to_dict()


def mark_outreach_sent(campaign_id: int, usernames: List[str], message_text: str) -> List[str]:
    """Mark draft messages as sent. Returns list of sent usernames."""
    sent = []
    with get_session() as s:
        for username in usernames:
            m = s.query(OutreachMessage).filter_by(
                campaign_id=campaign_id, username=username.lower(), status="draft"
            ).first()
            if m:
                m.status = "sent"
                m.message_text = message_text
                m.sent_at = datetime.now()
                sent.append(m.username)
        s.commit()
    return sent


def claim_outreach_delivery(campaign_id: int, username: str, message_text: str) -> bool:
    """Atomically move one draft to ``sending`` and store its message text.

    A single UPDATE filtered on ``status='draft'`` means concurrent callers
    race safely: only one sees a changed row. Returns False if the row was
    already claimed (or is missing / not a draft).
    """
    with get_session() as s:
        count = s.query(OutreachMessage).filter(
            OutreachMessage.campaign_id == campaign_id,
            func.lower(OutreachMessage.username) == (username or "").lower(),
            OutreachMessage.status == "draft",
        ).update(
            {"status": "sending", "message_text": message_text},
            synchronize_session=False,
        )
        s.commit()
        return count > 0


def finish_outreach_delivery(campaign_id: int, username: str, confirmed: bool) -> bool:
    """Settle a claimed delivery: ``sent`` if confirmed, otherwise ``unknown``.

    Touches only rows still in ``sending`` and never returns a row to
    ``draft``. Returns True when a row changed.
    """
    values = {"status": "sent", "sent_at": datetime.now()} if confirmed else {"status": "unknown"}
    with get_session() as s:
        count = s.query(OutreachMessage).filter(
            OutreachMessage.campaign_id == campaign_id,
            func.lower(OutreachMessage.username) == (username or "").lower(),
            OutreachMessage.status == "sending",
        ).update(values, synchronize_session=False)
        s.commit()
        return count > 0


def confirm_outreach(campaign_id: int, username: str) -> Optional[Dict]:
    """Confirm an outreach (mark as accepted and add creator to campaign)."""
    with get_session() as s:
        m = s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username.lower()
        ).first()
        if not m:
            return None
        m.status = "accepted"
        m.responded_at = datetime.now()

        # Resolve platform: stored on the outreach message, then fall back to
        # the NetworkCreator roster entry (handles pre-migration rows where
        # OutreachMessage.platform is empty), then hard-default to tiktok.
        nc = s.query(NetworkCreator).filter(
            func.lower(NetworkCreator.username) == m.username.lower()
        ).first()
        stored_platform = (m.platform or "").strip().lower()
        if stored_platform:
            platform = stored_platform
        elif nc and (nc.platform or "").strip():
            platform = nc.platform.strip().lower()
        else:
            platform = "tiktok"

        # Add creator to campaign if not already there for this platform.
        # (campaign_id, username, platform) is the booking identity — a creator
        # may hold separate TikTok and Instagram rows on the same campaign.
        existing = s.query(Creator).filter_by(
            campaign_id=campaign_id, username=m.username, platform=platform
        ).first()
        if not existing:
            cr = Creator(
                campaign_id=campaign_id,
                username=m.username,
                posts_owed=m.posts_offered,
                total_rate=m.rate_offered,
                per_post_rate=m.rate_offered / max(m.posts_offered, 1),
                platform=platform,
                added_date=datetime.now().strftime("%Y-%m-%d"),
                status="active",
            )
            if nc:
                if nc.paypal_email:
                    cr.paypal_email = nc.paypal_email
                if nc.niches:
                    cr.niches = nc.niches
            s.add(cr)

        s.commit()
        return m.to_dict()


# ── Internal Creator Groups ───────────────────────────────────────────
#
# Groups bucket internal creators by who books them, label, niche, or
# any custom criteria. A creator can belong to many groups.

def _group_to_dict(group: "InternalCreatorGroup", member_count: int) -> Dict:
    return {
        "id": group.id,
        "slug": group.slug or "",
        "title": group.title or "",
        "kind": group.kind or "custom",
        "sort_order": group.sort_order or 0,
        "tracker_id": getattr(group, "tracker_id", None) or "",
        "created_at": group.created_at.isoformat() if group.created_at else "",
        "member_count": member_count,
    }


def list_internal_groups() -> List[Dict]:
    """List all internal creator groups with member counts."""
    with get_session() as s:
        rows = (
            s.query(
                InternalCreatorGroup,
                func.count(InternalCreatorGroupMember.username).label("n"),
            )
            .outerjoin(
                InternalCreatorGroupMember,
                InternalCreatorGroupMember.group_id == InternalCreatorGroup.id,
            )
            .group_by(InternalCreatorGroup.id)
            .order_by(InternalCreatorGroup.sort_order, InternalCreatorGroup.title)
            .all()
        )
        return [_group_to_dict(g, int(n or 0)) for g, n in rows]


def get_internal_group(identifier) -> Optional[Dict]:
    """Get a group by id or slug."""
    with get_session() as s:
        q = s.query(InternalCreatorGroup)
        if isinstance(identifier, int) or (isinstance(identifier, str) and identifier.isdigit()):
            g = q.filter_by(id=int(identifier)).first()
        else:
            g = q.filter_by(slug=str(identifier)).first()
        if not g:
            return None
        n = s.query(func.count(InternalCreatorGroupMember.username))\
            .filter_by(group_id=g.id).scalar() or 0
        return _group_to_dict(g, int(n))


def create_internal_group(slug: str, title: str, kind: str = "custom",
                          sort_order: int = 0) -> Optional[Dict]:
    """Create a new group. Returns the group dict, or None if slug already exists."""
    slug = (slug or "").strip().lower()
    title = (title or "").strip()
    if not slug or not title:
        return None
    with get_session() as s:
        if s.query(InternalCreatorGroup).filter_by(slug=slug).first():
            return None
        g = InternalCreatorGroup(
            slug=slug,
            title=title,
            kind=(kind or "custom").strip().lower(),
            sort_order=int(sort_order or 0),
        )
        s.add(g)
        s.commit()
        s.refresh(g)
        return _group_to_dict(g, 0)


def update_internal_group(group_id: int, fields: Dict) -> Optional[Dict]:
    """Update mutable fields on a group (title, kind, sort_order)."""
    with get_session() as s:
        g = s.query(InternalCreatorGroup).filter_by(id=group_id).first()
        if not g:
            return None
        if "title" in fields and fields["title"]:
            g.title = str(fields["title"]).strip()
        if "kind" in fields and fields["kind"]:
            g.kind = str(fields["kind"]).strip().lower()
        if "sort_order" in fields:
            try:
                g.sort_order = int(fields["sort_order"])
            except (TypeError, ValueError):
                pass
        if "tracker_id" in fields:
            # "" / None clears the link; any other value pins the UUID.
            tid = fields["tracker_id"]
            g.tracker_id = (str(tid).strip() or None) if tid else None
        s.commit()
        n = s.query(func.count(InternalCreatorGroupMember.username))\
            .filter_by(group_id=g.id).scalar() or 0
        return _group_to_dict(g, int(n))


def delete_internal_group(group_id: int) -> bool:
    """Delete a group and all its memberships. Returns True if deleted."""
    with get_session() as s:
        g = s.query(InternalCreatorGroup).filter_by(id=group_id).first()
        if not g:
            return False
        s.delete(g)  # cascade removes members
        s.commit()
        return True


def get_group_members(group_id: int) -> List[str]:
    """List usernames belonging to a group."""
    with get_session() as s:
        rows = s.query(InternalCreatorGroupMember.username)\
            .filter_by(group_id=group_id)\
            .order_by(InternalCreatorGroupMember.username)\
            .all()
        return [r[0] for r in rows]


def add_group_members(group_id: int, usernames: List[str]) -> List[str]:
    """Add usernames to a group. Returns list of actually-added usernames.

    Unknown usernames are silently skipped (so the caller can add creators
    independently). Already-member usernames are also skipped.
    """
    cleaned = [u.strip().lstrip("@").strip().lower() for u in usernames if u]
    cleaned = [u for u in cleaned if u]
    if not cleaned:
        return []
    with get_session() as s:
        if not s.query(InternalCreatorGroup).filter_by(id=group_id).first():
            return []
        # Skip usernames that don't exist in internal_creators.
        known = {
            r[0].lower() for r in s.query(InternalCreator.username)
            .filter(func.lower(InternalCreator.username).in_(cleaned)).all()
        }
        # Skip already-members.
        already = {
            r[0].lower() for r in s.query(InternalCreatorGroupMember.username)
            .filter(InternalCreatorGroupMember.group_id == group_id,
                    func.lower(InternalCreatorGroupMember.username).in_(cleaned))
            .all()
        }
        added = []
        for u in cleaned:
            if u in known and u not in already:
                s.add(InternalCreatorGroupMember(group_id=group_id, username=u))
                added.append(u)
                already.add(u)
        s.commit()
        return added


def remove_group_member(group_id: int, username: str) -> bool:
    """Remove a single username from a group."""
    uname = username.strip().lstrip("@").lower()
    with get_session() as s:
        n = s.query(InternalCreatorGroupMember).filter(
            InternalCreatorGroupMember.group_id == group_id,
            func.lower(InternalCreatorGroupMember.username) == uname,
        ).delete(synchronize_session=False)
        s.commit()
        return n > 0


def get_groups_for_creator(username: str) -> List[Dict]:
    """List all groups a creator belongs to."""
    uname = username.strip().lstrip("@").lower()
    with get_session() as s:
        groups = (
            s.query(InternalCreatorGroup)
            .join(
                InternalCreatorGroupMember,
                InternalCreatorGroupMember.group_id == InternalCreatorGroup.id,
            )
            .filter(func.lower(InternalCreatorGroupMember.username) == uname)
            .order_by(InternalCreatorGroup.sort_order, InternalCreatorGroup.title)
            .all()
        )
        return [_group_to_dict(g, 0) for g in groups]


# ── Internal Creator Stats ────────────────────────────────────────────
#
# Stats pull directly from InternalVideoCache, which already holds a
# 30-day rolling window of scraped posts. We filter by upload_date (stored
# as a YYYYMMDD string, which sorts lexicographically), so "last N days"
# is a simple string comparison.

def _cutoff_yyyymmdd(days: int) -> str:
    return (datetime.now() - timedelta(days=int(days or 30))).strftime("%Y%m%d")


def get_creator_stats(username: str, days: int = 30) -> Dict:
    """Stats for a single internal creator over the last N days.

    Returns: { username, days, total_posts, total_views, total_likes,
               posts_by_song: [{song, artist, posts, views}], top_posts: [...] }
    """
    uname = username.strip().lstrip("@").lower()
    cutoff = _cutoff_yyyymmdd(days)

    with get_session() as s:
        videos = (
            s.query(InternalVideoCache)
            .filter(
                func.lower(InternalVideoCache.username) == uname,
                InternalVideoCache.upload_date >= cutoff,
            )
            .all()
        )

        total_posts = len(videos)
        total_views = sum(int(v.views or 0) for v in videos)
        total_likes = sum(int(v.likes or 0) for v in videos)

        # Group by (song, artist)
        by_song: Dict[tuple, Dict] = {}
        for v in videos:
            key = ((v.song or "").strip(), (v.artist or "").strip())
            slot = by_song.setdefault(key, {"song": key[0], "artist": key[1],
                                            "posts": 0, "views": 0, "likes": 0})
            slot["posts"] += 1
            slot["views"] += int(v.views or 0)
            slot["likes"] += int(v.likes or 0)

        posts_by_song = sorted(by_song.values(), key=lambda r: r["views"], reverse=True)

        top_posts = sorted(
            (v.to_dict() for v in videos),
            key=lambda p: p.get("views", 0),
            reverse=True,
        )[:10]

        return {
            "username": uname,
            "days": int(days),
            "cutoff": cutoff,
            "total_posts": total_posts,
            "total_views": total_views,
            "total_likes": total_likes,
            "posts_by_song": posts_by_song,
            "top_posts": top_posts,
        }


def get_group_stats(group_id: int, days: int = 30) -> Optional[Dict]:
    """Aggregate stats for a group over the last N days.

    Returns: { group: {...}, days, total_posts, total_views, total_likes,
               creators: [{username, posts, views, likes}], top_songs: [...] }

    Source of attribution (RTA-13):
      1. Videos with rows in `internal_video_group_attribution` for this
         group are attributed via the side-table (point-in-time, durable
         against later re-tagging).
      2. Videos with NO side-table rows at all (historical, pre-RTA-13)
         fall back to runtime membership join against
         `internal_creator_group_members`.

      As all videos get attribution rows on new scrapes, the fallback
      shrinks over time. Backfill of historical videos is out of scope
      for this ticket.
    """
    group = get_internal_group(group_id)
    if not group:
        return None

    members = get_group_members(group_id)
    cutoff = _cutoff_yyyymmdd(days)

    with get_session() as s:
        # (1) Side-table-attributed videos for this group.
        attributed_videos = (
            s.query(InternalVideoCache)
            .join(
                InternalVideoGroupAttribution,
                InternalVideoGroupAttribution.video_id == InternalVideoCache.id,
            )
            .filter(
                InternalVideoGroupAttribution.group_id == group_id,
                InternalVideoCache.upload_date >= cutoff,
            )
            .all()
        )

        # (2) Runtime-join fallback for historical (un-attributed) videos.
        # Anti-join: videos whose username currently belongs to the group
        # but which have NO row in `internal_video_group_attribution` at
        # all. Once a video has any attribution row, it's owned by the
        # side-table — we don't double-count it through the fallback.
        legacy_videos: List[InternalVideoCache] = []
        members_lower = [m.lower() for m in members] if members else []
        if members_lower:
            attributed_ids_subq = (
                s.query(InternalVideoGroupAttribution.video_id).subquery()
            )
            legacy_videos = (
                s.query(InternalVideoCache)
                .filter(
                    func.lower(InternalVideoCache.username).in_(members_lower),
                    InternalVideoCache.upload_date >= cutoff,
                    ~InternalVideoCache.id.in_(s.query(attributed_ids_subq.c.video_id)),
                )
                .all()
            )

        # Union — videos are disjoint by construction (attributed set
        # excludes legacy set via the anti-join above).
        videos = list(attributed_videos) + list(legacy_videos)

        if not videos and not members:
            return {
                "group": group,
                "days": int(days),
                "total_posts": 0,
                "total_views": 0,
                "total_likes": 0,
                "creators": [],
                "top_songs": [],
            }

        # Per-creator rollup. Seed slots for current members so a
        # zero-post member still surfaces in the response.
        per_creator: Dict[str, Dict] = {
            m: {"username": m, "posts": 0, "views": 0, "likes": 0} for m in members_lower
        }
        # Per-song rollup
        by_song: Dict[tuple, Dict] = {}

        for v in videos:
            uname = (v.username or "").lower()
            slot = per_creator.setdefault(
                uname, {"username": uname, "posts": 0, "views": 0, "likes": 0}
            )
            slot["posts"] += 1
            slot["views"] += int(v.views or 0)
            slot["likes"] += int(v.likes or 0)

            key = ((v.song or "").strip(), (v.artist or "").strip())
            s_slot = by_song.setdefault(
                key, {"song": key[0], "artist": key[1], "posts": 0, "views": 0}
            )
            s_slot["posts"] += 1
            s_slot["views"] += int(v.views or 0)

        creators_ranked = sorted(
            per_creator.values(), key=lambda r: r["views"], reverse=True
        )
        top_songs = sorted(
            by_song.values(), key=lambda r: r["views"], reverse=True
        )[:10]

        return {
            "group": group,
            "days": int(days),
            "cutoff": cutoff,
            "total_posts": sum(c["posts"] for c in creators_ranked),
            "total_views": sum(c["views"] for c in creators_ranked),
            "total_likes": sum(c["likes"] for c in creators_ranked),
            "creators": creators_ranked,
            "top_songs": top_songs,
        }


# ===================================================================
# TidesTrackers (folder overlay)
# ===================================================================
#
# Tracker data lives in TidesTracker (Supabase). The helpers below only
# manage local groups and the join from a TidesTracker UUID to a group.

def list_tracker_groups() -> List[Dict]:
    """List all tracker groups with assignment counts."""
    with get_session() as s:
        rows = (
            s.query(
                TrackerGroup,
                func.count(TrackerGroupAssignment.tracker_id).label("n"),
            )
            .outerjoin(
                TrackerGroupAssignment,
                TrackerGroupAssignment.group_id == TrackerGroup.id,
            )
            .group_by(TrackerGroup.id)
            .order_by(TrackerGroup.sort_order, TrackerGroup.title)
            .all()
        )
        return [g.to_dict(int(n or 0)) for g, n in rows]


def create_tracker_group(slug: str, title: str, sort_order: int = 0) -> Optional[Dict]:
    """Create a tracker group. Returns the group dict, or None on conflict."""
    slug = (slug or "").strip().lower()
    title = (title or "").strip()
    if not slug or not title:
        return None
    with get_session() as s:
        if s.query(TrackerGroup).filter_by(slug=slug).first():
            return None
        g = TrackerGroup(slug=slug, title=title, sort_order=int(sort_order or 0))
        s.add(g)
        s.commit()
        s.refresh(g)
        return g.to_dict(0)


def delete_tracker_group(group_id: int) -> bool:
    """Delete a tracker group and all its assignments."""
    with get_session() as s:
        g = s.query(TrackerGroup).filter_by(id=group_id).first()
        if not g:
            return False
        s.delete(g)
        s.commit()
        return True


def get_tracker_assignments() -> Dict[str, int]:
    """Return {tracker_id: group_id} for every assigned tracker."""
    with get_session() as s:
        rows = s.query(TrackerGroupAssignment.tracker_id, TrackerGroupAssignment.group_id).all()
        return {tid: gid for tid, gid in rows}


def set_tracker_assignment(tracker_id: str, group_id: Optional[int]) -> None:
    """Assign a tracker to a group, or clear its assignment if group_id is None."""
    tid = (tracker_id or "").strip()
    if not tid:
        return
    with get_session() as s:
        existing = s.query(TrackerGroupAssignment).filter_by(tracker_id=tid).first()
        if group_id is None:
            if existing:
                s.delete(existing)
                s.commit()
            return
        if existing:
            existing.group_id = int(group_id)
        else:
            s.add(TrackerGroupAssignment(tracker_id=tid, group_id=int(group_id)))
        s.commit()


def get_tracker_names() -> Dict[str, str]:
    """Return {tracker_id: display_name} for every tracker with a local rename."""
    with get_session() as s:
        rows = s.query(TrackerName.tracker_id, TrackerName.display_name).all()
        return {tid: name for tid, name in rows}


def set_tracker_name(tracker_id: str, display_name: Optional[str]) -> None:
    """Set or clear a local display-name override for a tracker."""
    tid = (tracker_id or "").strip()
    if not tid:
        return
    cleaned = (display_name or "").strip()
    with get_session() as s:
        existing = s.query(TrackerName).filter_by(tracker_id=tid).first()
        if not cleaned:
            if existing:
                s.delete(existing)
                s.commit()
            return
        if existing:
            existing.display_name = cleaned
        else:
            s.add(TrackerName(tracker_id=tid, display_name=cleaned))
        s.commit()


def get_tracker_campaign_links() -> Dict[str, str]:
    """Return {tracker_id: campaign_slug} for every linked tracker."""
    with get_session() as s:
        rows = s.query(TrackerCampaignLink.tracker_id, TrackerCampaignLink.campaign_slug).all()
        return {tid: slug for tid, slug in rows}


def get_tracker_id_for_campaign(slug: str) -> str:
    """Return the TidesTracker UUID linked to this campaign, or empty string.

    Checks two sources in order:
        1. campaigns.tracker_campaign_id (newer canonical field)
        2. tracker_campaign_links overlay table (legacy manual mapping)

    The unification work folds these into one — until then, both are checked.
    """
    if not slug:
        return ""
    with get_session() as s:
        # Source 1 — campaigns row
        c = s.query(Campaign).filter_by(slug=slug).first()
        if c and (c.tracker_campaign_id or "").strip():
            return c.tracker_campaign_id

        # Source 2 — overlay table
        row = s.query(TrackerCampaignLink).filter_by(campaign_slug=slug).first()
        if row:
            return row.tracker_id or ""
    return ""


def get_tracker_ids_for_campaign(slug: str) -> List[str]:
    """Return every TidesTracker UUID tied to this campaign, without repeats.

    Same two sources as `get_tracker_id_for_campaign`, but all of them: the
    campaigns row first, then each tracker_campaign_links row naming the
    slug. A campaign can own more than one client page, and anything that
    writes to "the campaign's trackers" has to reach every one.
    """
    if not slug:
        return []
    found: List[str] = []
    with get_session() as s:
        c = s.query(Campaign.tracker_campaign_id).filter_by(slug=slug).first()
        if c and (c[0] or "").strip():
            found.append(c[0].strip())
        rows = (
            s.query(TrackerCampaignLink.tracker_id)
            .filter_by(campaign_slug=slug)
            .order_by(TrackerCampaignLink.tracker_id)
            .all()
        )
        for (tracker_id,) in rows:
            tid = (tracker_id or "").strip()
            if tid and tid not in found:
                found.append(tid)
    return found


def get_campaign_to_tracker_map() -> Dict[str, str]:
    """Return {campaign_slug: tracker_id} for every campaign that has a
    tracker (from either source). Used by the cron to look up trackers in
    bulk without hitting the DB once per campaign.
    """
    result: Dict[str, str] = {}
    with get_session() as s:
        # Source 1
        for c in s.query(Campaign.slug, Campaign.tracker_campaign_id).all():
            slug, tid = c[0], (c[1] or "").strip()
            if slug and tid:
                result[slug] = tid
        # Source 2 — fill in gaps without overwriting source 1
        for row in s.query(TrackerCampaignLink.campaign_slug, TrackerCampaignLink.tracker_id).all():
            slug, tid = row[0], (row[1] or "").strip()
            if slug and tid and slug not in result:
                result[slug] = tid
    return result


def set_tracker_campaign_link(
    tracker_id: str,
    campaign_slug: Optional[str],
    display_name: Optional[str] = None,
) -> None:
    """Link tracker to a campaign by slug, or clear if slug is None/empty.

    When ``display_name`` is provided and no ``tracker_names`` row exists
    for this tracker yet, populate one in the same transaction. Existing
    name overrides are never clobbered — users can rename freely without
    fear of a re-link wiping their label.

    Atomic: the link row and the name row land in one commit. This is the
    forward fix for RTA-41 (tracker_names population gap).
    """
    tid = (tracker_id or "").strip()
    if not tid:
        return
    slug = (campaign_slug or "").strip()
    cleaned_name = (display_name or "").strip()
    with get_session() as s:
        existing = s.query(TrackerCampaignLink).filter_by(tracker_id=tid).first()
        if not slug:
            if existing:
                s.delete(existing)
                s.commit()
            return
        if existing:
            existing.campaign_slug = slug
        else:
            s.add(TrackerCampaignLink(tracker_id=tid, campaign_slug=slug))

        # Ensure tracker_names has a row for this tracker. Only fill it
        # in when the caller supplied a name and no override exists —
        # never overwrite a manual rename.
        if cleaned_name:
            existing_name = s.query(TrackerName).filter_by(tracker_id=tid).first()
            if not existing_name:
                s.add(TrackerName(tracker_id=tid, display_name=cleaned_name))

        s.commit()


def get_tracker_archives() -> Dict[str, datetime]:
    """Return {tracker_id: archived_at} for every archived (soft-deleted) tracker."""
    with get_session() as s:
        rows = s.query(TrackerArchive.tracker_id, TrackerArchive.archived_at).all()
        return {tid: ts for tid, ts in rows}


def archive_tracker(tracker_id: str) -> bool:
    """Soft-delete a tracker by recording an archived_at timestamp.

    Idempotent: if the tracker is already archived, the existing timestamp
    is preserved. Returns True if a row was inserted or already existed.
    """
    tid = (tracker_id or "").strip()
    if not tid:
        return False
    with get_session() as s:
        existing = s.query(TrackerArchive).filter_by(tracker_id=tid).first()
        if existing:
            return True
        s.add(TrackerArchive(tracker_id=tid, archived_at=datetime.now()))
        s.commit()
        return True


def unarchive_tracker(tracker_id: str) -> bool:
    """Clear the archive flag for a tracker. Returns True if a row was removed."""
    tid = (tracker_id or "").strip()
    if not tid:
        return False
    with get_session() as s:
        existing = s.query(TrackerArchive).filter_by(tracker_id=tid).first()
        if not existing:
            return False
        s.delete(existing)
        s.commit()
        return True


def is_tracker_archived(tracker_id: str) -> bool:
    """Check whether a tracker has been soft-deleted."""
    tid = (tracker_id or "").strip()
    if not tid:
        return False
    with get_session() as s:
        return s.query(TrackerArchive).filter_by(tracker_id=tid).first() is not None


def get_inbox_messages(
    intent: str = "",
    direction: str = "",
    days: int = 30,
    limit: int = 200,
) -> List[Dict]:
    """List messages in the inbox, newest first, with optional filters."""
    cutoff = datetime.now() - timedelta(days=int(days or 30))
    with get_session() as s:
        q = s.query(ManyChatMessage).filter(ManyChatMessage.received_at >= cutoff)
        if intent:
            q = q.filter(ManyChatMessage.intent == intent.strip().lower())
        if direction:
            q = q.filter(ManyChatMessage.direction == direction.strip().lower())
        q = q.order_by(desc(ManyChatMessage.received_at)).limit(int(limit or 200))
        return [m.to_dict() for m in q.all()]


def get_subscriber_thread(subscriber_id: str, limit: int = 200) -> List[Dict]:
    """Return the full conversation with one subscriber, oldest first."""
    with get_session() as s:
        q = (
            s.query(ManyChatMessage)
            .filter_by(subscriber_id=subscriber_id)
            .order_by(ManyChatMessage.received_at)
            .limit(int(limit or 200))
        )
        return [m.to_dict() for m in q.all()]


def get_unclassified_messages(limit: int = 50) -> List[Dict]:
    """Return inbound messages that haven't been classified by Claude yet."""
    with get_session() as s:
        q = (
            s.query(ManyChatMessage)
            .filter(
                ManyChatMessage.direction == "in",
                ManyChatMessage.classified_at.is_(None),
            )
            .order_by(ManyChatMessage.received_at)
            .limit(int(limit or 50))
        )
        return [m.to_dict() for m in q.all()]


def inbox_intent_counts(days: int = 30) -> Dict[str, int]:
    """Count messages by intent over the last N days (for dashboard widgets)."""
    cutoff = datetime.now() - timedelta(days=int(days or 30))
    with get_session() as s:
        rows = (
            s.query(ManyChatMessage.intent, func.count(ManyChatMessage.id))
            .filter(
                ManyChatMessage.direction == "in",
                ManyChatMessage.received_at >= cutoff,
            )
            .group_by(ManyChatMessage.intent)
            .all()
        )
        return {(intent or "unclassified"): int(n) for intent, n in rows}
