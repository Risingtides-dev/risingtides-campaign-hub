"""Self-healing reads for booked social accounts.

Every booked account must be read every day. When the normal read fails, this
module fixes what it can inside the same run and only escalates true dead ends:

1. Permanent identity. Every successful TikTok read stores the account's
   permanent ``user_id`` and ``sec_uid``. A handle that stops working is read
   by ``sec_uid`` instead, and a renamed account is followed to its new handle.
2. Correct labels. yt-dlp cannot tell a deleted, renamed, private or hidden
   profile apart, so a failed read is settled by TikTok's own answer: the
   profile page status (10221 = no such handle, 10222 = private) and, for a
   missing handle, the author of a post we already hold.
3. Fallback chain per account: yt-dlp by handle -> yt-dlp by permanent id ->
   Apify (missed accounts only, capped per run) -> phone recovery queue.
4. Watchdog. Accounts with no read for 24 hours are escalated only when no
   automatic step is left, once per state, with the one action a person must
   take. A later successful read clears it.

The booked handle (``creators.username``) is the booking and payout key, so it
is never rewritten here. The identity row records the current handle, the
scraper follows it, and the creator's notes get one audit line.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, List, Optional

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=24)
PHONE_STUCK_AFTER = timedelta(hours=6)
DEFAULT_APIFY_CAP = 25
PROBE_TIMEOUT_SECS = 15
BOOKING_PROBE_TIMEOUT_SECS = 6
POSTS_TO_RESOLVE = 3

# Labels a person must act on: no automatic step can read these accounts.
TERMINAL_LABELS = {"deleted", "not_found", "private_unreadable"}
# Labels the phone reader can still try (it views as a signed-in person).
PHONE_LABELS = {
    "private", "restricted", "blocked", "rate_limited", "timeout",
    "extractor_broken", "profile_hidden", "unknown", "apify_failed",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _norm(handle: str) -> str:
    return (handle or "").strip().lstrip("@").lower()


def next_step(label: str, handle: str, current_handle: str = "", platform: str = "tiktok") -> str:
    """The one action that follows from a label, in plain words."""
    site = "Instagram" if platform == "instagram" else "TikTok"
    if label == "ok":
        return "None. Read fine."
    if label == "renamed":
        return (f"None. The {site} handle changed to @{current_handle}; "
                "the scraper follows it automatically.")
    if label == "deleted":
        return f"Replace this creator. The {site} account @{handle} was deleted or banned."
    if label == "not_found":
        return (f"Check the handle with the creator. {site} has no account @{handle} "
                "and we hold no post that leads to a new handle.")
    if label == "private_unreadable":
        return (f"Ask @{handle} to make the account public. It is private and the "
                "phone reader could not see it either.")
    if label == "phone_stuck":
        return "Start the phone recovery worker. Its queue has not been picked up."
    if label == "unchecked":
        return "None yet. The next scrape checks this account."
    if label in PHONE_LABELS:
        return "None yet. Retried automatically; queued for the phone reader."
    return "None yet. Retried automatically on the next run."


# ── TikTok public pages ───────────────────────────────────────────────

def _http_get(url: str, timeout: float) -> tuple:
    """GET a public TikTok page. Returns (status_code, text). Tests stub this."""
    import requests
    from src.scrapers.yt_dlp_runner import _DEFAULT_UA

    resp = requests.get(
        url,
        headers={
            "User-Agent": os.environ.get("TIKTOK_USER_AGENT", _DEFAULT_UA),
            "Accept-Language": "en-US,en;q=0.9",
        },
        timeout=timeout,
    )
    return resp.status_code, resp.text


_BLOB = re.compile(
    r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.S,
)


def parse_rehydration(html: str) -> Optional[dict]:
    """Return TikTok's embedded page data scope, or None when absent."""
    match = _BLOB.search(html or "")
    if not match:
        return None
    try:
        scope = json.loads(match.group(1)).get("__DEFAULT_SCOPE__")
    except (ValueError, AttributeError):
        return None
    return scope if isinstance(scope, dict) else None


@dataclass
class Probe:
    label: str
    user_id: str = ""
    sec_uid: str = ""
    current_handle: str = ""
    detail: str = ""


def _transport_label(exc: Exception) -> str:
    name = type(exc).__name__.lower()
    return "timeout" if "timeout" in name else "unknown"


def _http_label(status: int) -> Optional[str]:
    if status == 429:
        return "rate_limited"
    if status == 403:
        return "blocked"
    if status == 404:
        return "not_found"
    if status >= 400:
        return "unknown"
    return None


def _author_probe(author: dict, detail: str) -> Probe:
    uid = str(author.get("id") or "").strip()
    sec = str(author.get("secUid") or "").strip()
    handle = _norm(str(author.get("uniqueId") or ""))
    return Probe(
        label="private" if author.get("privateAccount") else "ok",
        user_id=uid if uid.isdigit() else "",
        sec_uid=sec if sec.startswith("MS4w") else "",
        current_handle=handle,
        detail=detail,
    )


def probe_profile(handle: str, timeout: float = PROBE_TIMEOUT_SECS) -> Probe:
    """Ask TikTok's public profile page what state the handle is in.

    Status codes are TikTok's own: 0 with user data = exists (``privateAccount``
    says private), 10221 / 10202 = no account under this handle (deleted OR
    renamed), 10222 = private.
    """
    try:
        status, text = _http_get(f"https://www.tiktok.com/@{_norm(handle)}", timeout)
    except Exception as exc:  # transport failure, never a verdict on the account
        return Probe(label=_transport_label(exc), detail="profile fetch failed")
    http_label = _http_label(status)
    if http_label:
        return Probe(label=http_label, detail=f"profile http {status}")
    scope = parse_rehydration(text)
    if scope is None:
        # A challenge or block page carries no account data.
        return Probe(label="blocked", detail="profile page had no account data")
    detail = scope.get("webapp.user-detail") or {}
    try:
        code = int(detail.get("statusCode") or 0)
    except (TypeError, ValueError):
        code = -1
    user = (detail.get("userInfo") or {}).get("user") or {}
    if code == 0 and user:
        return _author_probe(user, "profile status 0")
    if code in (10221, 10202):
        return Probe(label="not_found", detail=f"profile status {code}")
    if code == 10222:
        return Probe(label="private", detail="profile status 10222")
    return Probe(label="unknown", detail=f"profile status {code}")


def resolve_from_posts(urls: Iterable[str], timeout: float = PROBE_TIMEOUT_SECS) -> Optional[Probe]:
    """Find who owns posts we already hold for a handle.

    A post keeps its id when its creator changes handle, and TikTok's post page
    names the current author. All answering posts must agree on the author id;
    a disagreement returns None rather than guessing.
    """
    found: List[Probe] = []
    tried = 0
    for url in urls:
        if tried >= POSTS_TO_RESOLVE:
            break
        tried += 1
        try:
            status, text = _http_get(url, timeout)
        except Exception:
            continue
        if status >= 400:
            continue
        scope = parse_rehydration(text) or {}
        item = ((scope.get("webapp.video-detail") or {}).get("itemInfo") or {}).get("itemStruct") or {}
        author = item.get("author") or {}
        if author.get("uniqueId") and (author.get("id") or author.get("secUid")):
            found.append(_author_probe(author, "post author"))
    if not found:
        return None
    ids = {p.user_id or p.sec_uid for p in found}
    if len(ids) != 1:
        log.warning("account_health: held posts disagree on their author; not resolving")
        return None
    return found[0]


# ── Storage ───────────────────────────────────────────────────────────

def _session():
    from campaign_manager import db as _db
    return _db.get_session()


def load_identities(platform: str, handles: Iterable[str]) -> Dict[str, dict]:
    from campaign_manager.models import AccountIdentity

    wanted = sorted({_norm(h) for h in handles if _norm(h)})
    if not wanted:
        return {}
    with _session() as s:
        rows = s.query(AccountIdentity).filter(
            AccountIdentity.platform == platform,
            AccountIdentity.handle.in_(wanted),
        ).all()
        return {r.handle: {**r.to_dict(), "sec_uid": r.sec_uid or "",
                           "_last_ok_at": r.last_ok_at, "_first_seen_at": r.first_seen_at,
                           "_escalated_label": r.escalated_label or ""}
                for r in rows}


def _get_or_create(s, platform: str, handle: str, now: datetime):
    from campaign_manager.models import AccountIdentity

    row = s.query(AccountIdentity).filter_by(platform=platform, handle=handle).first()
    if row is None:
        row = AccountIdentity(platform=platform, handle=handle, first_seen_at=now,
                              label="unchecked", fail_streak=0)
        s.add(row)
    return row


def _apply_ids(row, user_id: str = "", sec_uid: str = "", current_handle: str = "") -> None:
    # Never replace a stored permanent id with a different one: a handle that
    # now answers with another id belongs to someone else (handled upstream).
    if user_id and not row.user_id:
        row.user_id = user_id
    if sec_uid and not row.sec_uid:
        row.sec_uid = sec_uid
    if current_handle:
        row.current_handle = current_handle


def record_read_ok(platform: str, handle: str, tier: str, *, user_id: str = "",
                   sec_uid: str = "", current_handle: str = "",
                   now: Optional[datetime] = None) -> None:
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    handle = _norm(handle)
    with _session() as s:
        row = _get_or_create(s, platform, handle, now)
        _apply_ids(row, user_id, sec_uid, current_handle)
        renamed = bool(row.current_handle) and row.current_handle != handle
        row.label = "renamed" if renamed else "ok"
        row.label_detail = ""
        row.last_ok_at = now
        row.last_ok_tier = tier
        row.last_checked_at = now
        row.fail_streak = 0
        row.escalated_label = ""
        row.escalated_at = None
        row.updated_at = now
        s.query(PhoneRecoveryJob).filter(
            PhoneRecoveryJob.platform == platform,
            PhoneRecoveryJob.handle == handle,
            PhoneRecoveryJob.status.in_(("pending", "claimed")),
        ).update({"status": "superseded", "finished_at": now}, synchronize_session=False)
        s.commit()


def record_failure(platform: str, handle: str, label: str, detail: str = "", *,
                   user_id: str = "", sec_uid: str = "", current_handle: str = "",
                   now: Optional[datetime] = None) -> None:
    now = now or _now()
    handle = _norm(handle)
    with _session() as s:
        row = _get_or_create(s, platform, handle, now)
        _apply_ids(row, user_id, sec_uid, current_handle)
        row.label = label
        row.label_detail = (detail or "")[:500]
        row.last_checked_at = now
        row.fail_streak = (row.fail_streak or 0) + 1
        row.updated_at = now
        s.commit()


def held_post_urls(handle: str, limit: int = 10) -> List[str]:
    """Post URLs we already hold for a TikTok handle, newest first."""
    from sqlalchemy import func
    from campaign_manager.models import MatchedVideo

    handle = _norm(handle)
    urls: List[str] = []
    with _session() as s:
        rows = (
            s.query(MatchedVideo.url)
            .filter(func.lower(MatchedVideo.account) == f"@{handle}")
            .filter(func.coalesce(MatchedVideo.platform, "tiktok") == "tiktok")
            .order_by(MatchedVideo.id.desc())
            .limit(limit * 3)
            .all()
        )
    for (url,) in rows:
        if url and "/video/" in url and url not in urls:
            urls.append(url)
    if len(urls) < limit:
        try:
            from src.scrapers.master_tracker import load_account_cache
            cached, _ = load_account_cache(f"@{handle}", "tiktok")
            for v in cached or []:
                url = v.get("url") or ""
                if "/video/" in url and url not in urls:
                    urls.append(url)
        except Exception:
            pass
    return urls[:limit]


def add_rename_note(handle: str, current_handle: str, user_id: str, now: Optional[datetime] = None) -> int:
    """Append one audit line to every active booking row for a renamed handle."""
    from sqlalchemy import func
    from campaign_manager.models import Campaign, Creator

    now = now or _now()
    marker = f"TikTok handle is now @{current_handle}"
    line = (f"[auto {now.date().isoformat()}] {marker} (same account"
            f"{', id ' + user_id if user_id else ''}). The scraper follows it; the booking keeps @{handle}.")
    changed = 0
    with _session() as s:
        rows = (
            s.query(Creator)
            .join(Campaign, Campaign.id == Creator.campaign_id)
            .filter(func.lower(Creator.username) == handle)
            .filter(func.coalesce(Creator.platform, "tiktok") == "tiktok")
            .filter(func.coalesce(Campaign.completion_status, "") != "completed")
            .all()
        )
        for row in rows:
            if marker in (row.notes or ""):
                continue
            row.notes = ((row.notes or "").rstrip() + "\n" + line).strip()
            changed += 1
        s.commit()
    return changed


# ── Phone recovery queue (the hook the burner-phone worker fills) ─────

def enqueue_phone(platform: str, handle: str, reason: str, *, sec_uid: str = "",
                  current_handle: str = "", cron_log_id: Optional[int] = None,
                  now: Optional[datetime] = None) -> int:
    """Queue an account for the phone reader. One open job per account."""
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    handle = _norm(handle)
    with _session() as s:
        job = s.query(PhoneRecoveryJob).filter(
            PhoneRecoveryJob.platform == platform,
            PhoneRecoveryJob.handle == handle,
            PhoneRecoveryJob.status.in_(("pending", "claimed")),
        ).first()
        if job is None:
            job = PhoneRecoveryJob(platform=platform, handle=handle, status="pending",
                                   enqueued_at=now, videos=[])
            s.add(job)
        job.reason = reason
        job.sec_uid = sec_uid or job.sec_uid
        job.current_handle = current_handle or job.current_handle or ""
        job.cron_log_id = cron_log_id
        s.commit()
        return job.id


def claim_phone_jobs(worker: str, limit: int = 5, now: Optional[datetime] = None) -> List[dict]:
    """Phone worker: take up to ``limit`` pending jobs (oldest first)."""
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    with _session() as s:
        jobs = (
            s.query(PhoneRecoveryJob)
            .filter(PhoneRecoveryJob.status == "pending")
            .order_by(PhoneRecoveryJob.enqueued_at)
            .with_for_update(skip_locked=True)
            .limit(max(1, min(int(limit), 50)))
            .all()
        )
        for job in jobs:
            job.status = "claimed"
            job.claimed_at = now
            job.worker = (worker or "")[:100]
        s.commit()
        return [j.to_dict() for j in jobs]


_VIDEO_FIELDS = ("url", "views", "likes", "timestamp", "upload_date", "song",
                 "artist", "music_id", "extracted_sound_id")


def _clean_phone_video(platform: str, handle: str, raw) -> Optional[dict]:
    """Validate one post a phone worker returned (it crosses a trust boundary)."""
    if not isinstance(raw, dict):
        return None
    url = raw.get("url")
    host = "instagram.com" if platform == "instagram" else "tiktok.com"
    if not isinstance(url, str) or not url.startswith("https://") or host not in url:
        return None
    video = {k: raw[k] for k in _VIDEO_FIELDS if k in raw}
    for key in ("views", "likes"):
        value = video.get(key, 0)
        video[key] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    ts = video.get("timestamp")
    if not isinstance(ts, str):
        return None
    try:
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    for key in ("song", "artist", "music_id", "extracted_sound_id", "upload_date"):
        if key in video and not isinstance(video[key], str):
            video[key] = str(video[key])
    video["account"] = f"@{handle}"
    video["platform"] = platform
    return video


def complete_phone_job(job_id: int, *, videos: Optional[list] = None,
                       failure_label: str = "", now: Optional[datetime] = None) -> dict:
    """Phone worker: report a claimed job as read (``videos``) or failed.

    ``failure_label`` is one of ``private`` (could not see a private account),
    ``deleted`` or ``unknown``. Invalid posts are dropped, never stored.
    """
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    with _session() as s:
        job = s.get(PhoneRecoveryJob, int(job_id))
        if job is None or job.status != "claimed":
            raise ValueError("job is not claimed")
        if failure_label:
            if failure_label not in ("private", "deleted", "unknown"):
                raise ValueError("failure_label must be private, deleted or unknown")
            job.status = "failed"
            job.result_label = failure_label
            job.videos = []
        else:
            clean = [v for v in (_clean_phone_video(job.platform, job.handle, raw)
                                 for raw in (videos or [])) if v]
            job.status = "done"
            job.result_label = "ok"
            job.videos = clean
        job.finished_at = now
        s.commit()
        return job.to_dict()


def take_phone_results(platform: str, now: Optional[datetime] = None) -> List[dict]:
    """Return finished phone jobs for a platform not yet used by a run; mark them used."""
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    out = []
    with _session() as s:
        jobs = s.query(PhoneRecoveryJob).filter(
            PhoneRecoveryJob.platform == platform,
            PhoneRecoveryJob.status.in_(("done", "failed")),
        ).with_for_update(skip_locked=True).all()
        for job in jobs:
            out.append({**job.to_dict(), "videos": list(job.videos or [])})
            job.status = "ingested" if job.status == "done" else "failed_seen"
        s.commit()
    return out


def phone_queue_status(now: Optional[datetime] = None) -> dict:
    """One status line for the phone queue (house rule: every queue says its state)."""
    from sqlalchemy import func
    from campaign_manager.models import PhoneRecoveryJob

    now = now or _now()
    with _session() as s:
        pending = s.query(func.count(PhoneRecoveryJob.id)).filter(
            PhoneRecoveryJob.status == "pending").scalar() or 0
        claimed = s.query(func.count(PhoneRecoveryJob.id)).filter(
            PhoneRecoveryJob.status == "claimed").scalar() or 0
        oldest = s.query(func.min(PhoneRecoveryJob.enqueued_at)).filter(
            PhoneRecoveryJob.status == "pending").scalar()
        last_wake = s.query(func.max(PhoneRecoveryJob.claimed_at)).scalar()
    age = (now - oldest) if oldest else None
    stuck = bool(age and age > PHONE_STUCK_AFTER)
    age_text = f"{int(age.total_seconds() // 3600)}h{int(age.total_seconds() % 3600 // 60):02d}m" if age else "none"
    line = (f"phone_recovery live {claimed}/1, queued {pending}, oldest pending {age_text}, "
            f"last wake {_iso(last_wake) or 'never'}" + (" STUCK" if stuck else ""))
    return {"line": line, "pending": pending, "claimed": claimed,
            "oldest_pending_at": _iso(oldest), "stuck": stuck}


# ── The heal pass ─────────────────────────────────────────────────────

@dataclass
class HealResult:
    reads: Dict[str, dict] = field(default_factory=dict)
    renamed: List[dict] = field(default_factory=list)
    apify_used: int = 0
    apify_skipped_cap: int = 0
    errors: List[str] = field(default_factory=list)


def _reason_of(outcome: dict) -> str:
    err = str(outcome.get("error") or "")
    if err.startswith("source_fetch_failed:"):
        return err.split(":", 1)[1] or "unknown"
    if err.startswith("native subprocess crash"):
        return "extractor_broken"
    return "unknown"


def _apify_cap() -> int:
    raw = os.environ.get("APIFY_FALLBACK_MAX_ACCOUNTS", "")
    try:
        return max(0, int(raw)) if raw.strip() else DEFAULT_APIFY_CAP
    except ValueError:
        return DEFAULT_APIFY_CAP


def _store(shared_videos: dict, handle: str, videos: List[dict]) -> None:
    for v in videos:
        v["account"] = f"@{handle}"
    shared_videos[handle] = list(videos)


def _safe(result: HealResult, what: str, fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        # The heal pass must never sink the run; the failure is reported in
        # the run summary (and the watchdog) instead of only a log line.
        result.errors.append(f"{what}: {type(exc).__name__}")
        log.warning("account_health: %s failed: %s", what, type(exc).__name__)
        return None


def heal_tiktok(
    outcomes: Dict[str, dict],
    shared_videos: Dict[str, list],
    *,
    start_date=None,
    scrape_fn: Callable,
    cron_log_id: Optional[int] = None,
    apify_fn: Optional[Callable] = None,
    video_limit: int = 50,
    now: Optional[datetime] = None,
) -> HealResult:
    """Heal every failed TikTok read in place and report each account's tier.

    ``outcomes`` is the yt-dlp pass's per-handle map; ``identity`` entries are
    consumed. Healed accounts become ``ok``/``empty`` with a ``tier``; others
    keep their failure and gain a precise ``label``.
    """
    from src.scrapers.master_tracker import TikTokScrapeError

    now = now or _now()
    result = HealResult()
    seen_ids = {h: o.pop("identity", None) for h, o in outcomes.items()}
    stored = _safe(result, "load identities", load_identities, "tiktok", outcomes.keys()) or {}

    # 0. Posts the phone reader brought back since the last run.
    phone_done: Dict[str, dict] = {}
    for job in _safe(result, "phone results", take_phone_results, "tiktok", now) or []:
        phone_done[_norm(job["handle"])] = job

    failed: List[str] = []
    for handle, outcome in outcomes.items():
        h = _norm(handle)
        if outcome.get("status") in ("ok", "empty"):
            ident = seen_ids.get(handle) or {}
            prior = stored.get(h) or {}
            if prior.get("user_id") and ident.get("user_id") and prior["user_id"] != ident["user_id"]:
                # The handle now belongs to a different account. Drop what it
                # returned and follow the booked account by its permanent id.
                shared_videos.pop(h, None)
                outcome.update(status="error", video_count=0, error="source_fetch_failed:handle_reused")
                failed.append(handle)
                continue
            _safe(result, "record read", record_read_ok, "tiktok", h, "ytdlp",
                  user_id=ident.get("user_id", ""), sec_uid=ident.get("sec_uid", ""),
                  current_handle=ident.get("current_handle", ""), now=now)
            result.reads[h] = {"platform": "tiktok", "status": "ok", "tier": "ytdlp",
                               "label": "ok", "video_count": outcome.get("video_count", 0)}
        else:
            failed.append(handle)

    apify_queue: List[tuple] = []
    pending: Dict[str, dict] = {}
    for handle in failed:
        h = _norm(handle)
        outcome = outcomes[handle]
        first_error = outcome.get("error")
        label = _reason_of(outcome)
        ident = dict(stored.get(h) or {})
        detail = f"yt-dlp: {label}"

        job = phone_done.get(h)
        if job and job.get("status") == "done":
            videos = list(job.get("videos") or [])
            _store(shared_videos, h, videos)
            outcome.update(status="ok" if videos else "empty", video_count=len(videos),
                           error=None, tier="phone", healed_from=first_error)
            _safe(result, "record read", record_read_ok, "tiktok", h, "phone", now=now)
            result.reads[h] = {"platform": "tiktok", "status": "ok", "tier": "phone",
                               "label": "ok", "video_count": len(videos)}
            continue
        phone_verdict = bool(job and job.get("result_label") in ("private", "deleted"))
        if phone_verdict:
            label = "private_unreadable" if job["result_label"] == "private" else "deleted"

        if label == "handle_reused":
            label = "renamed"
        elif not ident.get("sec_uid") and not phone_verdict:
            # yt-dlp's not_found / profile_hidden cannot tell deleted from
            # renamed from private: TikTok's own pages decide.
            probe = probe_profile(h)
            detail += f"; {probe.detail}"
            if probe.label in ("ok", "private") and probe.sec_uid:
                ident.update(user_id=probe.user_id, sec_uid=probe.sec_uid,
                             current_handle=probe.current_handle)
            if probe.label == "private":
                label = "private"
            elif probe.label == "ok":
                if label in TERMINAL_LABELS:
                    label = "unknown"  # the handle answers now; read it by id
            elif probe.label == "not_found":
                urls = _safe(result, "held posts", held_post_urls, h) or []
                owner = resolve_from_posts(urls) if urls else None
                if owner is not None:
                    ident.update(user_id=owner.user_id, sec_uid=owner.sec_uid,
                                 current_handle=owner.current_handle)
                    label = ("renamed" if owner.current_handle and owner.current_handle != h
                             else "profile_hidden")
                    detail += f"; post author @{owner.current_handle}"
                else:
                    label = "deleted" if urls else "not_found"
            elif probe.label in ("rate_limited", "blocked", "timeout"):
                label = probe.label

        # 1. yt-dlp by permanent id.
        if ident.get("sec_uid") and label not in TERMINAL_LABELS and label != "private":
            sink: dict = {}
            try:
                videos = scrape_fn(
                    f"@{h}", start_date=start_date, limit=video_limit, use_cache=True,
                    source=f"tiktokuser:{ident['sec_uid']}", identity=sink,
                )
            except TikTokScrapeError as exc:
                detail += f"; by id: {exc.reason}"
                videos = None
            except Exception as exc:
                detail += f"; by id: {type(exc).__name__}"
                videos = None
            if videos is not None:
                current = sink.get("current_handle") or ident.get("current_handle") or ""
                _store(shared_videos, h, videos)
                outcome.update(status="ok" if videos else "empty", video_count=len(videos),
                               error=None, tier="ytdlp_id", healed_from=first_error)
                _safe(result, "record read", record_read_ok, "tiktok", h, "ytdlp_id",
                      user_id=sink.get("user_id") or ident.get("user_id", ""),
                      sec_uid=ident["sec_uid"], current_handle=current, now=now)
                renamed = bool(current) and current != h
                if renamed:
                    added = _safe(result, "rename note", add_rename_note, h, current,
                                  sink.get("user_id") or ident.get("user_id", ""), now)
                    result.renamed.append({"booked": h, "current": current, "notes_added": added or 0})
                result.reads[h] = {"platform": "tiktok", "status": "ok", "tier": "ytdlp_id",
                                   "label": "renamed" if renamed else "ok",
                                   "current_handle": current, "video_count": len(videos)}
                continue

        pending[h] = {"label": label, "detail": detail, "ident": ident, "handle": handle}
        # Apify cannot read a private or missing account either.
        if label not in TERMINAL_LABELS and label != "private":
            apify_queue.append((h, ident.get("current_handle") or h))

    # 2. Apify for the accounts still missing (only those, capped per run).
    cap = _apify_cap()
    batch, over = apify_queue[:cap], apify_queue[cap:]
    result.apify_skipped_cap = len(over)
    if batch:
        fn = apify_fn
        if fn is None:
            from campaign_manager.services.apify_scraper import scrape_profiles_by_account as fn
        try:
            by_handle = fn([read_as for _, read_as in batch])
            result.apify_used = len(batch)
        except Exception as exc:
            by_handle = {}
            code = str(exc) if type(exc).__name__ == "ApifyTikTokError" else type(exc).__name__
            result.errors.append(f"apify tier: {code}")
        for h, read_as in batch:
            videos = by_handle.get(read_as) or []
            if not videos:
                pending[h]["detail"] += "; apify: no posts"
                continue
            _store(shared_videos, h, videos)
            outcome = outcomes[pending[h]["handle"]]
            outcome.update(status="ok", video_count=len(videos), error=None,
                           tier="apify", healed_from=outcome.get("error"))
            ident = pending.pop(h)["ident"]
            _safe(result, "record read", record_read_ok, "tiktok", h, "apify",
                  current_handle=ident.get("current_handle", ""), now=now)
            result.reads[h] = {"platform": "tiktok", "status": "ok", "tier": "apify",
                               "label": "ok", "video_count": len(videos)}

    # 3. Phone tier, or a precise dead end.
    for h, info in pending.items():
        label, ident = info["label"], info["ident"]
        _safe(result, "record failure", record_failure, "tiktok", h, label, info["detail"],
              user_id=ident.get("user_id", ""), sec_uid=ident.get("sec_uid", ""),
              current_handle=ident.get("current_handle", ""), now=now)
        status = "failed"
        if label not in TERMINAL_LABELS:
            queued = _safe(result, "phone enqueue", enqueue_phone, "tiktok", h, label,
                           sec_uid=ident.get("sec_uid", ""),
                           current_handle=ident.get("current_handle", ""),
                           cron_log_id=cron_log_id, now=now)
            status = "pending_phone" if queued else "failed"
        result.reads[h] = {"platform": "tiktok", "status": status, "tier": None, "label": label,
                           "next_step": next_step(label, h, ident.get("current_handle", "")),
                           "video_count": outcomes[info["handle"]].get("video_count", 0)}
    return result


def heal_instagram(requested: Iterable[str], outcomes: Dict[str, dict], *,
                   cron_log_id: Optional[int] = None, now: Optional[datetime] = None) -> HealResult:
    """Record Instagram reads; queue failed accounts for the phone reader.

    Instagram already reads through Apify, so the next automatic tier is the
    phone. Posts the phone reader returned are handed back for this run.
    """
    from campaign_manager.services.apify_instagram import clean_username

    now = now or _now()
    result = HealResult()
    by_name = {clean_username(k): v for k, v in (outcomes or {}).items()}
    phone_done = {}
    for job in _safe(result, "phone results", take_phone_results, "instagram", now) or []:
        phone_done[_norm(job["handle"])] = job
    for name in sorted({clean_username(n) for n in requested} - {""}):
        outcome = by_name.get(name) or {}
        status = outcome.get("status")
        if status in ("ok", "empty"):
            _safe(result, "record read", record_read_ok, "instagram", name, "apify", now=now)
            result.reads[name] = {"platform": "instagram", "status": "ok", "tier": "apify", "label": "ok"}
            continue
        job = phone_done.get(name)
        if job and job.get("status") == "done":
            _safe(result, "record read", record_read_ok, "instagram", name, "phone", now=now)
            result.reads[name] = {"platform": "instagram", "status": "ok", "tier": "phone",
                                  "label": "ok", "videos": list(job.get("videos") or [])}
            continue
        err = str(outcome.get("error") or "").lower()
        label = ("private_unreadable" if job and job.get("result_label") == "private"
                 else "deleted" if job and job.get("result_label") == "deleted"
                 else "private" if "private" in err
                 else "apify_failed" if "apify" in err or not outcome else "unknown")
        _safe(result, "record failure", record_failure, "instagram", name, label,
              (outcome.get("error") or "no outcome")[:200], now=now)
        st = "failed"
        if label not in TERMINAL_LABELS:
            st = "pending_phone" if _safe(result, "phone enqueue", enqueue_phone, "instagram", name,
                                          label, cron_log_id=cron_log_id, now=now) else "failed"
        result.reads[name] = {"platform": "instagram", "status": st, "tier": None, "label": label,
                              "next_step": next_step(label, name, platform="instagram")}
    return result


# ── Watchdog ──────────────────────────────────────────────────────────

def watchdog(booked: Dict[str, Iterable[str]], campaigns_by_account: Optional[Dict[tuple, list]] = None,
             *, now: Optional[datetime] = None) -> dict:
    """Escalate only accounts no automatic step can read, once per state.

    ``booked`` maps platform -> handles on active bookings. Returns the alerts
    that are new this run, all open ones, and the phone queue status line.
    """
    from campaign_manager.models import AccountIdentity

    now = now or _now()
    campaigns_by_account = campaigns_by_account or {}
    queue = phone_queue_status(now)
    new_alerts, still_open, waiting = [], [], 0
    with _session() as s:
        for platform, handles in booked.items():
            names = sorted({_norm(h) for h in handles if _norm(h)})
            if not names:
                continue
            rows = s.query(AccountIdentity).filter(
                AccountIdentity.platform == platform, AccountIdentity.handle.in_(names),
            ).all()
            for row in rows:
                fresh = row.last_ok_at and now - row.last_ok_at <= STALE_AFTER
                if fresh:
                    continue
                label = row.label or "unknown"
                old_enough = row.first_seen_at is None or now - row.first_seen_at > STALE_AFTER
                if label not in TERMINAL_LABELS:
                    if not (old_enough and queue["stuck"]):
                        waiting += 1
                        continue
                    label = "phone_stuck"
                alert = {
                    "platform": platform,
                    "account": f"@{row.handle}",
                    "label": label,
                    "reason": row.label or "unknown",
                    "next_step": next_step(label, row.handle, row.current_handle or "", platform),
                    "campaigns": sorted(campaigns_by_account.get((platform, row.handle), [])),
                    "last_ok_at": _iso(row.last_ok_at),
                }
                still_open.append(alert)
                if row.escalated_label != label:
                    row.escalated_label = label
                    row.escalated_at = now
                    new_alerts.append(alert)
        s.commit()
    return {"new_alerts": new_alerts, "open_alerts": still_open,
            "waiting_on_automatic_steps": waiting, "phone_queue": queue}


# ── Booking-time check ────────────────────────────────────────────────

BOOKING_FLAG_LABELS = {"not_found", "private", "deleted", "renamed", "private_unreadable"}


def check_booking(platform: str, handle: str) -> dict:
    """Check a newly booked account and remember it, without blocking the booking.

    TikTok accounts get one quick public-profile probe. A definitive answer
    (exists / private / no such account) is stored and shown to the booker;
    anything else (blocked host, timeout) leaves the account ``unchecked`` for
    the next scrape, which reads it from a host TikTok serves.
    """
    h = _norm(handle)
    now = _now()
    out = {"label": "unchecked", "message": next_step("unchecked", h, platform=platform)}
    if platform == "tiktok":
        probe = probe_profile(h, timeout=BOOKING_PROBE_TIMEOUT_SECS)
        if probe.label in ("ok", "private", "not_found"):
            out = {"label": probe.label, "message": next_step(probe.label, h, probe.current_handle, platform)}
            if probe.label == "private":
                out["message"] = ("Account is private. The scraper cannot read it; "
                                  "ask the creator to make it public.")
    try:
        with _session() as s:
            row = _get_or_create(s, platform, h, now)
            if out["label"] != "unchecked":
                if platform == "tiktok" and out["label"] in ("ok", "private"):
                    _apply_ids(row, probe.user_id, probe.sec_uid, probe.current_handle)
                if row.label in ("unchecked", "", None) or out["label"] != "ok":
                    row.label = out["label"]
                row.last_checked_at = now
            row.updated_at = now
            s.commit()
    except Exception as exc:
        log.warning("account_health: booking check not stored: %s", type(exc).__name__)
    return out


def account_flags(platform_handles: Iterable[tuple]) -> Dict[tuple, dict]:
    """Booker-facing flags for creators on a campaign page."""
    wanted: Dict[str, set] = {}
    for platform, handle in platform_handles:
        wanted.setdefault(platform or "tiktok", set()).add(_norm(handle))
    flags: Dict[tuple, dict] = {}
    for platform, handles in wanted.items():
        for h, ident in load_identities(platform, handles).items():
            label = ident.get("label") or "unchecked"
            if label in BOOKING_FLAG_LABELS:
                flags[(platform, h)] = {
                    "label": label,
                    "current_handle": ident.get("current_handle") or "",
                    "message": next_step(label, h, ident.get("current_handle") or "", platform),
                    "last_ok_at": ident.get("last_ok_at"),
                }
    return flags
