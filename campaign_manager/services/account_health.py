"""Self-healing reads for booked social accounts.

Every booked account must be read every day. When the normal read fails, this
module fixes what it can inside the same run and only escalates true dead ends:

1. Permanent identity. Every successful TikTok read stores the account's
   permanent ``user_id`` and ``sec_uid``. A handle that stops working is read
   by ``sec_uid`` instead, and a renamed account is followed to its new handle.
2. Correct labels. yt-dlp cannot tell a deleted, renamed, private or hidden
   profile apart, so a failed read is settled by TikTok's own answers: the
   profile page status (10222 = private; 10221/10202 = "no account under this
   handle", which TikTok also serves to blocked hosts, so it is only ever
   ``unconfirmed_not_found``) and the author of a post we already hold.
3. Fallback chain per account: yt-dlp by handle -> yt-dlp by permanent id ->
   Apify (missed accounts only, capped per run) -> the phone tier
   (burner-fallback, which reads the run report's still-failing accounts).
   "Deleted" needs the web, Apify and the signed-in phone to all fail.
4. Watchdog. Every automatic tier runs before it looks. It names an account
   only when it is confirmed deleted or has had no read for 24 hours, once per
   state, with the one action a person must take. A later read clears it.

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
DEFAULT_APIFY_CAP = 25
PROBE_TIMEOUT_SECS = 15
BOOKING_PROBE_TIMEOUT_SECS = 4
POSTS_TO_RESOLVE = 3
# A mass outage must not turn the heal pass into an hours-long serial crawl:
# after this many web probes, or this much wall time, the remaining failed
# accounts go straight to Apify (capped) and the phone tier.
HEAL_MAX_PROBES = 20
HEAL_BUDGET_SECS = 15 * 60

# Labels a person must act on at once: confirmed by more than one vantage.
TERMINAL_LABELS = {"deleted", "handle_reused"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _norm(handle: str) -> str:
    return (handle or "").strip().lstrip("@").lower()


def next_step(label: str, handle: str, current_handle: str = "", platform: str = "tiktok",
              *, stale: bool = False) -> str:
    """The one action that follows from a label, in plain words.

    ``stale`` means every automatic tier has failed for 24 hours.
    """
    site = "Instagram" if platform == "instagram" else "TikTok"
    if label == "ok":
        return "None. Read fine."
    if label == "renamed":
        return (f"None. The {site} handle changed to @{current_handle}; "
                "the scraper follows it automatically.")
    if label == "deleted":
        return (f"Replace this creator. The {site} account @{handle} could not be found "
                "from the web, Apify or the phone; it was deleted or banned.")
    if label == "phone_down":
        return "Get the phone fallback running again on the Studio; it is how this account gets read."
    if label == "handle_reused":
        return (f"Ask the creator for their new handle; @{handle} now belongs to a different "
                "TikTok account and none of our reads lead to theirs.")
    if not stale:
        if label == "unchecked":
            return "None yet. The next scrape checks this account."
        if label == "unconfirmed_not_found":
            return (f"None yet. {site}'s public page cannot find @{handle}; the scraper "
                    "double-checks it through Apify and the phone.")
        if label == "private":
            return (f"None yet, but @{handle} is private, so it may not be readable. "
                    "The phone tries it.")
        return "None yet. Retried automatically, then by the phone."
    if label == "private":
        return f"Ask @{handle} to make the account public; no reader could see it for 24 hours."
    if label == "unconfirmed_not_found":
        return (f"Ask the creator for their current handle and fix it on the campaign; "
                f"nothing could find @{handle} for 24 hours.")
    if label in ("blocked", "rate_limited", "timeout"):
        return (f"{site} has refused our reads of @{handle} for 24 hours; check the Studio's "
                "network and the Apify account.")
    if label == "apify_failed":
        return "Check the Apify account and token; Instagram reads have failed for 24 hours."
    return f"Look at the scraper run report for @{handle}; no tier could read it for 24 hours."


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
        from urllib.parse import quote
        status, text = _http_get(f"https://www.tiktok.com/@{quote(_norm(handle), safe='._')}", timeout)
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
    attempts = 0
    for url in urls:
        # Deleted posts must not use up the budget: stop after enough posts
        # answered, or after twice that many attempts.
        if len(found) >= POSTS_TO_RESOLVE or attempts >= 2 * POSTS_TO_RESOLVE:
            break
        attempts += 1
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


# ── Phone tier (the burner-phone fallback on the Studio) ──────────────
#
# The phone tier is a separate worker (burner-fallback). It reads the run
# report's ``cron_log.errors`` ("@handle: source_fetch_failed:<label>"), opens
# each still-failing account on a phone, merges the posts into the scraper's
# account cache and refreshes those campaigns. Its state file says which
# handles it could not find on two different days ("gone"); that is the second,
# signed-in vantage this module needs before calling an account deleted.

def phone_tier_home() -> str:
    return os.environ.get("BURNER_FALLBACK_HOME") or os.path.expanduser("~/dev/ec/burner-fallback")


def phone_tier_state() -> dict:
    """What the phone tier last said: status line and handles it parked as gone.

    Absent files (Railway, tests, or the worker not installed) mean "no phone
    tier here", reported as such rather than guessed.
    """
    home = phone_tier_home()
    out = {"present": False, "line": "", "stuck": False, "stopped": False, "gone": []}
    try:
        with open(os.path.join(home, "status.line"), encoding="utf-8") as fh:
            line = fh.read().strip()
        out.update(present=True, line=line[:500], stuck=" STUCK" in line, stopped=" STOPPED" in line)
    except OSError:
        pass
    try:
        with open(os.path.join(home, "state.json"), encoding="utf-8") as fh:
            state = json.load(fh)
        gone = state.get("gone") if isinstance(state, dict) else None
        if isinstance(gone, dict):
            out["gone"] = sorted(_norm(h) for h in gone if isinstance(h, str) and _norm(h))
        out["present"] = True
    except (OSError, ValueError):
        pass
    return out


# ── The heal pass ─────────────────────────────────────────────────────

@dataclass
class HealResult:
    reads: Dict[str, dict] = field(default_factory=dict)
    renamed: List[dict] = field(default_factory=list)
    apify_used: int = 0
    apify_skipped_cap: int = 0
    budget_skipped: int = 0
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
    apify_fn: Optional[Callable] = None,
    phone: Optional[dict] = None,
    video_limit: int = 50,
    now: Optional[datetime] = None,
) -> HealResult:
    """Heal every failed TikTok read in place and report each account's tier.

    ``outcomes`` is the yt-dlp pass's per-handle map; ``identity`` entries are
    consumed. Healed accounts become ``ok``/``empty`` with a ``tier``; others
    keep their failure, gain a precise ``label`` and are left for the phone
    tier (``pending_phone``).

    One logged-out answer never decides an account is gone: TikTok serves
    "Couldn't find this account" (10221) to blocked hosts and for hidden
    profiles too. A rename needs TikTok's post page AND a successful read by
    permanent id that shows the new handle. "Deleted" needs the phone tier to
    have failed to find the account as well.
    """
    from src.scrapers.master_tracker import TikTokScrapeError

    now = now or _now()
    result = HealResult()
    phone = phone if phone is not None else phone_tier_state()
    phone_gone = set(phone.get("gone") or [])
    seen_ids = {h: o.pop("identity", None) for h, o in outcomes.items()}
    stored = _safe(result, "load identities", load_identities, "tiktok", outcomes.keys()) or {}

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

    import time

    apify_queue: List[tuple] = []
    pending: Dict[str, dict] = {}
    deadline = time.monotonic() + HEAL_BUDGET_SECS
    probes = 0
    for handle in failed:
        h = _norm(handle)
        in_budget = time.monotonic() < deadline
        outcome = outcomes[handle]
        first_error = outcome.get("error")
        label = _reason_of(outcome)
        ident = dict(stored.get(h) or {})
        detail = f"yt-dlp: {label}"

        if label == "not_found":
            label = "unconfirmed_not_found"
        if label == "handle_reused" and not ident.get("sec_uid"):
            # The handle (and Apify, and a phone opening it) now reach someone
            # else. Only a held post whose author has the stored id can lead
            # to the booked account.
            urls = _safe(result, "held posts", held_post_urls, h) or []
            owner = resolve_from_posts(urls) if urls and in_budget else None
            if owner is not None and owner.user_id and owner.user_id == ident.get("user_id"):
                ident.update(sec_uid=owner.sec_uid, current_handle=owner.current_handle)
        elif label == "handle_reused":
            pass
        elif not in_budget or (not ident.get("sec_uid") and probes >= HEAL_MAX_PROBES):
            result.budget_skipped += 1
            detail += "; heal budget spent this run"
        elif not ident.get("sec_uid"):
            # yt-dlp cannot tell deleted, renamed, private and hidden apart.
            probes += 1
            probe = probe_profile(h)
            detail += f"; {probe.detail}"
            if probe.label in ("ok", "private") and probe.sec_uid:
                ident.update(user_id=probe.user_id, sec_uid=probe.sec_uid,
                             current_handle=probe.current_handle)
            if probe.label == "private":
                label = "private"
            elif probe.label == "not_found":
                urls = _safe(result, "held posts", held_post_urls, h) or []
                owner = resolve_from_posts(urls) if urls else None
                if owner is not None:
                    # A candidate only: the read by id below must confirm it.
                    ident.update(user_id=owner.user_id, sec_uid=owner.sec_uid,
                                 current_handle=owner.current_handle)
                    detail += f"; post author @{owner.current_handle}"
                    label = "profile_hidden"
                else:
                    label = "unconfirmed_not_found"
                    detail += "; no held post leads anywhere" if urls else "; no held posts"
            elif probe.label in ("rate_limited", "blocked", "timeout"):
                label = probe.label

        # 1. yt-dlp by permanent id.
        if in_budget and ident.get("sec_uid") and label != "private":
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
                current = sink.get("current_handle") or ""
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
        # Apify cannot read a private account either, and for a reused handle
        # it would read the wrong person.
        if label not in ("private", "handle_reused"):
            apify_queue.append((h, ident.get("current_handle") or h))

    # 2. Apify for the accounts still missing (only those, capped per run).
    cap = _apify_cap()
    batch, over = apify_queue[:cap], apify_queue[cap:]
    result.apify_skipped_cap = len(over)
    if batch:
        fn = apify_fn
        if fn is None:
            from campaign_manager.services.apify_scraper import scrape_profiles_by_account as fn
        apify_down = ""
        try:
            by_handle = fn([read_as for _, read_as in batch])
            result.apify_used = len(batch)
        except Exception as exc:
            by_handle = {}
            apify_down = str(exc) if type(exc).__name__ == "ApifyTikTokError" else type(exc).__name__
            result.errors.append(f"apify tier: {apify_down}")
        for h, read_as in batch:
            videos = by_handle.get(read_as) or []
            if not videos:
                pending[h]["detail"] += (f"; apify unavailable: {apify_down}" if apify_down
                                         else "; apify: no posts")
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

    # 3. Left for the phone tier, unless the phone already could not find it.
    for h, info in pending.items():
        label, ident = info["label"], info["ident"]
        if h in phone_gone and label in ("unconfirmed_not_found", "profile_hidden", "unknown"):
            label = "deleted"  # web, Apify and the signed-in phone all failed
        _safe(result, "record failure", record_failure, "tiktok", h, label, info["detail"],
              user_id=ident.get("user_id", ""), sec_uid=ident.get("sec_uid", ""),
              current_handle=ident.get("current_handle", ""), now=now)
        status = "failed" if label in TERMINAL_LABELS else "pending_phone"
        # The phone tier picks up "source_fetch_failed:<label>" lines. A reused
        # handle must not reach it: opening @handle would read a stranger.
        outcomes[info["handle"]]["error"] = (
            "handle_reused_needs_new_handle" if label == "handle_reused"
            else f"source_fetch_failed:{label}")
        result.reads[h] = {"platform": "tiktok", "status": status, "tier": None, "label": label,
                           "next_step": next_step(label, h, ident.get("current_handle", "")),
                           "video_count": outcomes[info["handle"]].get("video_count", 0)}
    return result


def heal_instagram(requested: Iterable[str], outcomes: Dict[str, dict], *,
                   now: Optional[datetime] = None) -> HealResult:
    """Record Instagram reads and label the failures.

    Instagram already reads through Apify; a failure stays ``pending_phone``
    until the watchdog's 24-hour line.
    """
    from campaign_manager.services.apify_instagram import clean_username

    now = now or _now()
    result = HealResult()
    by_name = {clean_username(k): v for k, v in (outcomes or {}).items()}
    for name in sorted({clean_username(n) for n in requested} - {""}):
        outcome = by_name.get(name) or {}
        if outcome.get("status") in ("ok", "empty"):
            _safe(result, "record read", record_read_ok, "instagram", name, "apify", now=now)
            result.reads[name] = {"platform": "instagram", "status": "ok", "tier": "apify", "label": "ok"}
            continue
        err = str(outcome.get("error") or "").lower()
        label = ("apify_failed" if "apify" in err or not outcome
                 else "private" if "private" in err else "unknown")
        _safe(result, "record failure", record_failure, "instagram", name, label,
              (outcome.get("error") or "no outcome")[:200], now=now)
        result.reads[name] = {"platform": "instagram", "status": "pending_phone", "tier": None,
                              "label": label, "next_step": next_step(label, name, platform="instagram")}
    return result


# ── Watchdog ──────────────────────────────────────────────────────────

def watchdog(booked: Dict[str, Iterable[str]], campaigns_by_account: Optional[Dict[tuple, list]] = None,
             *, phone: Optional[dict] = None, now: Optional[datetime] = None) -> dict:
    """Name every booked account a person must act on, once per state.

    By the time an account is here, every automatic tier has already run on
    it in this run (and the phone tier between runs). An account escalates
    when it is confirmed deleted, or when it has had no successful read for
    24 hours. Each alert carries the account, its reason and the one next
    step. A later successful read clears it (see ``record_read_ok``).
    """
    from campaign_manager.models import AccountIdentity

    now = now or _now()
    phone = phone if phone is not None else phone_tier_state()
    campaigns_by_account = campaigns_by_account or {}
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
                label = row.label or "unknown"
                # A confirmed dead end escalates now, however recent the last
                # good read was; anything else gets 24 hours of automatic tries.
                if (label not in TERMINAL_LABELS and row.last_ok_at
                        and now - row.last_ok_at <= STALE_AFTER):
                    continue
                if label in ("ok", "renamed"):
                    # Its last read was fine; it simply was not on this run's
                    # roster (or the run itself is late, which the runner's
                    # own status reports).
                    continue
                old_enough = row.first_seen_at is None or now - row.first_seen_at > STALE_AFTER
                if label not in TERMINAL_LABELS and not old_enough:
                    waiting += 1
                    continue
                if label not in TERMINAL_LABELS and platform == "tiktok" and (
                    not phone.get("present") or phone.get("stuck") or phone.get("stopped")
                ):
                    step = next_step("phone_down", row.handle, "", platform) + " " + (phone.get("line") or "")
                else:
                    step = next_step(label, row.handle, row.current_handle or "", platform, stale=True)
                alert = {
                    "platform": platform,
                    "account": f"@{row.handle}",
                    "reason": label,
                    "next_step": step.strip(),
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
            "waiting_on_automatic_steps": waiting, "phone_tier": phone}


# ── Booking-time check ────────────────────────────────────────────────

BOOKING_FLAG_LABELS = {"unconfirmed_not_found", "private", "deleted", "renamed"}


def check_booking(platform: str, handle: str) -> dict:
    """Check a newly booked account and remember it, without blocking the booking.

    TikTok accounts get one quick public-profile probe. An account that exists
    (public or private) is stored with its permanent id. "No account" from one
    logged-out page is shown as unconfirmed, never as dead. Anything else
    (blocked host, timeout) leaves the account ``unchecked`` for the next
    scrape, which reads it from a host TikTok serves.
    """
    h = _norm(handle)
    now = _now()
    out = {"label": "unchecked", "message": next_step("unchecked", h, platform=platform)}
    probe = None
    if platform == "tiktok":
        probe = probe_profile(h, timeout=BOOKING_PROBE_TIMEOUT_SECS)
        if probe.label in ("ok", "private"):
            out = {"label": probe.label, "message": next_step(probe.label, h, probe.current_handle, platform)}
        elif probe.label == "not_found":
            out = {"label": "unconfirmed_not_found",
                   "message": next_step("unconfirmed_not_found", h, platform=platform)}
    try:
        with _session() as s:
            row = _get_or_create(s, platform, h, now)
            if out["label"] != "unchecked":
                if probe is not None and out["label"] in ("ok", "private"):
                    _apply_ids(row, probe.user_id, probe.sec_uid, probe.current_handle)
                # A logged-out probe never overrides what reads already proved
                # (a followed rename, a recent good read).
                known = row.label == "renamed" or (
                    row.last_ok_at is not None and now - row.last_ok_at <= STALE_AFTER)
                if not known:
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
