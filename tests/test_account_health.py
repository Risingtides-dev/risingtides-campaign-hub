"""Self-healing account reads: labels, identity, fallback chain, watchdog.

The TikTok responses below are real captures from 2026-12-17 (yt-dlp
2026.03.17 against three booked handles that the old code labelled
``auth_required``). Network access is stubbed (see tests/conftest.py).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from campaign_manager import db
from campaign_manager.models import (
    AccountIdentity, Campaign, Creator, MatchedVideo, PhoneRecoveryJob,
)
from campaign_manager.services import account_health as ah
from campaign_manager.services.matching import merge_matched_videos
from src.scrapers.master_tracker import TikTokScrapeError, canonical_tiktok_post_url
from src.scrapers.yt_dlp_runner import diagnose_failure

# Real yt-dlp stderr for a renamed handle (@su4vi3d, now @rawdinii). The same
# two lines come back for deleted and private profiles too.
HIDDEN_PROFILE_STDERR = (
    "WARNING: [tiktok:user] This user's account is either private or has embedding disabled\n"
    "ERROR: [tiktok:user] su4vi3d: Unable to extract secondary user ID. If you are able to get "
    "the channel_id from a video posted by this user, try using \"tiktokuser:channel_id\" as "
    "the input URL (replacing `channel_id` with its actual value)\n"
)

SEC_OLD = "MS4wLjABAAAA2WsJlp-TvOuOvYl84RKtQ_Ny1v27sPLjNZAt2xGWM6cbZd72M61_My5XzoL5RhE6"


def _page(scope: dict) -> str:
    blob = json.dumps({"__DEFAULT_SCOPE__": scope})
    return f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{blob}</script></html>'


def profile_page(code: int, user: dict | None = None) -> str:
    detail = {"statusCode": code, "statusMsg": "", "needFix": False}
    if user is not None:
        detail["userInfo"] = {"user": user}
    return _page({"webapp.user-detail": detail})


def post_page(unique_id: str, user_id: str, sec_uid: str, private: bool = False) -> str:
    author = {"uniqueId": unique_id, "id": user_id, "secUid": sec_uid, "privateAccount": private}
    return _page({"webapp.video-detail": {"statusCode": 0, "itemInfo": {"itemStruct": {"author": author}}}})


def fake_web(monkeypatch, pages: dict):
    """Serve canned TikTok pages by URL; anything else is a 404."""
    calls = []

    def get(url, timeout):
        calls.append(url)
        value = pages.get(url)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, tuple):
            return value
        return (200, value) if value is not None else (404, "")

    monkeypatch.setattr(ah, "_http_get", get)
    return calls


# ── labels ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("stderr,label", [
    (HIDDEN_PROFILE_STDERR, "profile_hidden"),
    ("ERROR: HTTP Error 429: Too Many Requests", "rate_limited"),
    ("ERROR: HTTP Error 403: Forbidden", "blocked"),
    ("ERROR: [tiktok:user] x: Couldn't find this account (statusCode 10221)", "not_found"),
    ("ERROR: HTTP Error 404: Not Found", "not_found"),
    ("ERROR: [TikTok] 123: This account is private", "private"),
    ("ERROR: [TikTok] 123: This video is private", "private"),
    ("ERROR: [TikTok] 123: You do not have permission to view this post. Log into an account "
     "that has been granted permission", "restricted"),
    ("ERROR: Read timed out.", "timeout"),
    ("ERROR: [TikTok] 123: No video formats found!", "extractor_broken"),
    ("ERROR: something new", "unknown"),
])
def test_ytdlp_failure_labels_follow_real_tiktok_answers(stderr, label):
    assert diagnose_failure(stderr) == label


def test_hidden_profile_is_not_labelled_private_or_auth_required():
    # The old classifier read the word "private" in the warning and called
    # renamed and deleted accounts "auth_required".
    assert diagnose_failure(HIDDEN_PROFILE_STDERR) not in {"auth_required", "private"}


@pytest.mark.parametrize("status,body,label", [
    (200, profile_page(10221), "not_found"),
    (200, profile_page(10202), "not_found"),
    (200, profile_page(10222), "private"),
    (200, profile_page(0, {"id": "7500333336273060886", "secUid": SEC_OLD,
                            "uniqueId": "rawdinii", "privateAccount": False}), "ok"),
    (200, profile_page(0, {"id": "1", "secUid": "MS4wX", "uniqueId": "p", "privateAccount": True}), "private"),
    (200, "<html>verify you are human</html>", "blocked"),
    (403, "", "blocked"),
    (429, "", "rate_limited"),
])
def test_profile_probe_reads_tiktok_status_codes(monkeypatch, status, body, label):
    fake_web(monkeypatch, {"https://www.tiktok.com/@acct": (status, body)})
    assert ah.probe_profile("@Acct").label == label


def test_profile_probe_keeps_permanent_ids(monkeypatch):
    fake_web(monkeypatch, {"https://www.tiktok.com/@rawdinii": profile_page(0, {
        "id": "7500333336273060886", "secUid": SEC_OLD, "uniqueId": "rawdinii", "privateAccount": False})})
    probe = ah.probe_profile("rawdinii")
    assert (probe.user_id, probe.sec_uid, probe.current_handle) == ("7500333336273060886", SEC_OLD, "rawdinii")


def test_profile_probe_transport_failure_is_not_a_verdict(monkeypatch):
    class ReadTimeout(Exception):
        pass
    fake_web(monkeypatch, {"https://www.tiktok.com/@acct": ReadTimeout()})
    assert ah.probe_profile("acct").label == "timeout"


def test_posts_resolve_owner_only_when_they_agree(monkeypatch):
    a, b = "https://www.tiktok.com/@old/video/1", "https://www.tiktok.com/@old/video/2"
    fake_web(monkeypatch, {a: post_page("new", "9", SEC_OLD), b: post_page("new", "9", SEC_OLD)})
    owner = ah.resolve_from_posts([a, b])
    assert (owner.current_handle, owner.user_id) == ("new", "9")
    fake_web(monkeypatch, {a: post_page("new", "9", SEC_OLD), b: post_page("other", "8", "MS4wY")})
    assert ah.resolve_from_posts([a, b]) is None


def test_sec_uid_post_urls_become_public_handle_urls():
    url = f"https://www.tiktok.com/@{SEC_OLD}/video/7720263258770279693"
    assert canonical_tiktok_post_url(url, "thoughtswithred") == (
        "https://www.tiktok.com/@thoughtswithred/video/7720263258770279693")
    plain = "https://www.tiktok.com/@a/video/1"
    assert canonical_tiktok_post_url(plain, "b") == plain


def test_renamed_post_is_the_same_match_not_a_new_one():
    existing = [{"url": "https://www.tiktok.com/@su4vi3d/video/77", "views": 10, "likes": 1}]
    fresh = [{"url": "https://www.tiktok.com/@rawdinii/video/77", "views": 50, "likes": 2}]
    merged, new = merge_matched_videos(existing, fresh)
    assert new == 0
    assert merged == [{"url": "https://www.tiktok.com/@su4vi3d/video/77", "views": 50, "likes": 2}]


# ── heal pass (sqlite DB from the app fixture) ───────────────────────

@pytest.fixture
def store(app):
    with db.get_session() as s:
        camp = Campaign(slug="live", title="Live", artist="A", song="S", completion_status="booked")
        s.add(camp)
        s.commit()
        yield SimpleNamespace(campaign_id=camp.id)


def _book(store, handle, platform="tiktok"):
    with db.get_session() as s:
        s.add(Creator(campaign_id=store.campaign_id, username=handle, platform=platform,
                      status="active", notes=""))
        s.commit()


def _hold_post(store, handle, video_id):
    url = f"https://www.tiktok.com/@{handle}/video/{video_id}"
    with db.get_session() as s:
        s.add(MatchedVideo(campaign_id=store.campaign_id, url=url, account=f"@{handle}",
                           platform="tiktok"))
        s.commit()
    return url


def _failed(reason):
    return {"status": "error", "video_count": 0, "error": f"source_fetch_failed:{reason}"}


def _identity(handle, platform="tiktok"):
    with db.get_session() as s:
        row = s.query(AccountIdentity).filter_by(platform=platform, handle=handle).first()
        return row.to_dict() | {"sec_uid": row.sec_uid} if row else None


def no_apify(_handles):
    raise AssertionError("Apify must not be called")


def test_renamed_account_is_followed_by_id_and_read_in_the_same_run(monkeypatch, store):
    _book(store, "su4vi3d")
    post = _hold_post(store, "su4vi3d", 7713027040810781974)
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@su4vi3d": profile_page(10221),
        post: post_page("rawdinii", "7500333336273060886", SEC_OLD),
    })
    scraped = []

    def scrape(account, **kwargs):
        scraped.append((account, kwargs["source"]))
        kwargs["identity"].update(user_id="7500333336273060886", sec_uid=SEC_OLD, current_handle="rawdinii")
        return [{"url": "https://www.tiktok.com/@rawdinii/video/1", "account": "@su4vi3d"}]

    outcomes = {"su4vi3d": _failed("profile_hidden")}
    shared = {}
    result = ah.heal_tiktok(outcomes, shared, scrape_fn=scrape, apify_fn=no_apify)

    assert scraped == [("@su4vi3d", f"tiktokuser:{SEC_OLD}")]
    assert result.reads["su4vi3d"]["tier"] == "ytdlp_id"
    assert result.reads["su4vi3d"]["label"] == "renamed"
    assert outcomes["su4vi3d"]["status"] == "ok" and outcomes["su4vi3d"]["tier"] == "ytdlp_id"
    assert [v["account"] for v in shared["su4vi3d"]] == ["@su4vi3d"]
    ident = _identity("su4vi3d")
    assert ident["current_handle"] == "rawdinii" and ident["user_id"] == "7500333336273060886"
    with db.get_session() as s:
        creator = s.query(Creator).filter_by(username="su4vi3d").one()
        assert "TikTok handle is now @rawdinii" in creator.notes
        assert creator.username == "su4vi3d"  # booking / payout key is untouched
    # A second heal adds no second note.
    ah.heal_tiktok({"su4vi3d": _failed("profile_hidden")}, {}, scrape_fn=scrape, apify_fn=no_apify)
    with db.get_session() as s:
        assert s.query(Creator).filter_by(username="su4vi3d").one().notes.count("@rawdinii") == 1


def test_hidden_profile_with_same_handle_is_read_by_id(monkeypatch, store):
    post = _hold_post(store, "thoughtswithred", 7657443979482418446)
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@thoughtswithred": profile_page(10221),
        post: post_page("thoughtswithred", "7278022707416335403", SEC_OLD),
    })

    def scrape(account, **kwargs):
        kwargs["identity"].update(current_handle="thoughtswithred")
        return []

    result = ah.heal_tiktok({"thoughtswithred": _failed("profile_hidden")}, {},
                            scrape_fn=scrape, apify_fn=no_apify)
    assert result.reads["thoughtswithred"] == {
        "platform": "tiktok", "status": "ok", "tier": "ytdlp_id", "label": "ok",
        "current_handle": "thoughtswithred", "video_count": 0,
    }


def test_deleted_account_escalates_once_and_clears_on_read(monkeypatch, store):
    _book(store, "gone")
    post = _hold_post(store, "gone", 1)
    fake_web(monkeypatch, {"https://www.tiktok.com/@gone": profile_page(10221), post: (404, "")})
    result = ah.heal_tiktok({"gone": _failed("profile_hidden")}, {},
                            scrape_fn=no_apify, apify_fn=no_apify)
    assert result.reads["gone"]["label"] == "deleted"
    assert result.reads["gone"]["status"] == "failed"
    assert "Replace this creator" in result.reads["gone"]["next_step"]
    with db.get_session() as s:
        assert s.query(PhoneRecoveryJob).count() == 0  # a phone cannot read a deleted account

    first = ah.watchdog({"tiktok": ["gone"]}, {("tiktok", "gone"): ["live"]})
    assert [(a["account"], a["label"], a["campaigns"]) for a in first["new_alerts"]] == [("@gone", "deleted", ["live"])]
    assert "Replace this creator" in first["new_alerts"][0]["next_step"]
    second = ah.watchdog({"tiktok": ["gone"]})
    assert second["new_alerts"] == [] and len(second["open_alerts"]) == 1

    ah.record_read_ok("tiktok", "gone", "ytdlp")
    third = ah.watchdog({"tiktok": ["gone"]})
    assert third["open_alerts"] == [] and _identity("gone")["escalated_label"] == ""


def test_unknown_handle_with_no_posts_asks_to_check_spelling(monkeypatch, store):
    fake_web(monkeypatch, {"https://www.tiktok.com/@typo": profile_page(10221)})
    result = ah.heal_tiktok({"typo": _failed("profile_hidden")}, {}, scrape_fn=no_apify, apify_fn=no_apify)
    assert result.reads["typo"]["label"] == "not_found"
    assert "Check the handle" in result.reads["typo"]["next_step"]


def test_transient_failures_go_to_apify_with_a_cap_then_the_phone(monkeypatch, store):
    monkeypatch.setenv("APIFY_FALLBACK_MAX_ACCOUNTS", "1")
    fake_web(monkeypatch, {"https://www.tiktok.com/@a": (403, ""), "https://www.tiktok.com/@b": (429, "")})
    sent = []

    def apify(handles):
        sent.append(list(handles))
        return {"a": [{"url": "https://www.tiktok.com/@a/video/5", "account": "@a"}]}

    outcomes = {"a": _failed("blocked"), "b": _failed("rate_limited")}
    shared = {}
    result = ah.heal_tiktok(outcomes, shared, scrape_fn=no_apify, apify_fn=apify)
    assert sent == [["a"]]  # only missed accounts, never more than the cap
    assert result.reads["a"]["tier"] == "apify" and outcomes["a"]["status"] == "ok"
    assert result.reads["b"]["status"] == "pending_phone" and result.apify_skipped_cap == 1
    with db.get_session() as s:
        job = s.query(PhoneRecoveryJob).one()
        assert (job.handle, job.status, job.reason) == ("b", "pending", "rate_limited")


def test_private_account_skips_apify_and_queues_for_phone(monkeypatch, store):
    fake_web(monkeypatch, {"https://www.tiktok.com/@shy": profile_page(0, {
        "id": "5", "secUid": "MS4wShy", "uniqueId": "shy", "privateAccount": True})})
    result = ah.heal_tiktok({"shy": _failed("profile_hidden")}, {}, scrape_fn=no_apify, apify_fn=no_apify)
    assert result.reads["shy"]["status"] == "pending_phone" and result.reads["shy"]["label"] == "private"


def test_reused_handle_is_not_trusted_and_the_booked_account_is_followed(monkeypatch, store):
    ah.record_read_ok("tiktok", "swap", "ytdlp", user_id="111", sec_uid="MS4wOriginal", current_handle="swap")
    shared = {"swap": [{"url": "https://www.tiktok.com/@swap/video/9", "account": "@swap"}]}
    outcomes = {"swap": {"status": "ok", "video_count": 1, "error": None,
                         "identity": {"user_id": "222", "sec_uid": "MS4wStranger", "current_handle": "swap"}}}
    used = []

    def scrape(account, **kwargs):
        used.append(kwargs["source"])
        kwargs["identity"].update(current_handle="swap_new")
        return [{"url": "https://www.tiktok.com/@swap_new/video/3", "account": "@swap"}]

    result = ah.heal_tiktok(outcomes, shared, scrape_fn=scrape, apify_fn=no_apify)
    assert used == ["tiktokuser:MS4wOriginal"]
    assert [v["url"] for v in shared["swap"]] == ["https://www.tiktok.com/@swap_new/video/3"]
    assert result.reads["swap"]["label"] == "renamed"
    assert _identity("swap")["user_id"] == "111"


def test_phone_hook_round_trip_feeds_the_next_run(monkeypatch, store):
    fake_web(monkeypatch, {"https://www.tiktok.com/@p": (403, "")})
    ah.heal_tiktok({"p": _failed("restricted")}, {}, scrape_fn=no_apify,
                   apify_fn=lambda _h: {})
    [job] = ah.claim_phone_jobs("burner-1")
    assert job["handle"] == "p" and job["status"] == "claimed"
    ah.complete_phone_job(job["id"], videos=[
        {"url": "https://www.tiktok.com/@p/video/4", "timestamp": "2026-12-17T10:00:00+00:00", "views": 7},
        {"url": "javascript:alert(1)", "timestamp": "2026-12-17T10:00:00"},
        {"url": "https://www.tiktok.com/@p/video/5", "timestamp": "not a date"},
    ])
    shared = {}
    outcomes = {"p": _failed("restricted")}
    result = ah.heal_tiktok(outcomes, shared, scrape_fn=no_apify, apify_fn=no_apify)
    assert result.reads["p"]["tier"] == "phone"
    assert [v["url"] for v in shared["p"]] == ["https://www.tiktok.com/@p/video/4"]
    assert shared["p"][0]["account"] == "@p"
    with db.get_session() as s:
        assert s.query(PhoneRecoveryJob).one().status == "ingested"


def test_phone_failure_private_escalates_with_one_action(monkeypatch, store):
    fake_web(monkeypatch, {"https://www.tiktok.com/@locked": profile_page(10222)})
    ah.heal_tiktok({"locked": _failed("profile_hidden")}, {}, scrape_fn=no_apify, apify_fn=no_apify)
    [job] = ah.claim_phone_jobs("burner-1")
    ah.complete_phone_job(job["id"], failure_label="private")
    result = ah.heal_tiktok({"locked": _failed("profile_hidden")}, {}, scrape_fn=no_apify, apify_fn=no_apify)
    assert result.reads["locked"]["label"] == "private_unreadable"
    alerts = ah.watchdog({"tiktok": ["locked"]})["new_alerts"]
    assert alerts[0]["label"] == "private_unreadable"
    assert "make the account public" in alerts[0]["next_step"]


def test_stuck_phone_queue_says_so_and_names_the_action(store):
    long_ago = ah._now() - timedelta(hours=30)
    ah.record_failure("tiktok", "wait", "blocked", now=long_ago)
    ah.enqueue_phone("tiktok", "wait", "blocked", now=long_ago)
    status = ah.phone_queue_status()
    assert status["stuck"] and status["line"].startswith("phone_recovery live 0/1, queued 1, oldest pending 30h")
    assert status["line"].endswith("STUCK")
    [alert] = ah.watchdog({"tiktok": ["wait"]})["new_alerts"]
    assert alert["label"] == "phone_stuck" and "Start the phone recovery worker" in alert["next_step"]


def test_recent_failure_with_a_draining_queue_is_not_an_alert(store):
    ah.record_failure("tiktok", "fresh", "blocked")
    ah.enqueue_phone("tiktok", "fresh", "blocked")
    watch = ah.watchdog({"tiktok": ["fresh"]})
    assert watch["new_alerts"] == [] and watch["waiting_on_automatic_steps"] == 1


def test_instagram_failure_is_queued_and_success_recorded(store):
    result = ah.heal_instagram({"good", "bad"}, {
        "good": {"status": "ok"}, "bad": {"status": "error", "error": "instagram scrape failed: APIFY_API_TOKEN is not set"},
    })
    assert result.reads["good"]["tier"] == "apify"
    assert result.reads["bad"] == {
        "platform": "instagram", "status": "pending_phone", "tier": None, "label": "apify_failed",
        "next_step": ah.next_step("apify_failed", "bad", platform="instagram"),
    }


def test_heal_without_database_reports_instead_of_raising(monkeypatch):
    monkeypatch.setattr(db, "_SessionLocal", None)
    fake_web(monkeypatch, {})
    result = ah.heal_tiktok({"x": _failed("blocked")}, {}, scrape_fn=no_apify, apify_fn=lambda _h: {})
    assert result.reads["x"]["status"] == "failed"
    assert any(e.startswith("load identities") for e in result.errors)


# ── booking-time check ───────────────────────────────────────────────

def test_booking_check_flags_missing_and_private_accounts(monkeypatch, store):
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@nobody": profile_page(10221),
        "https://www.tiktok.com/@shy": profile_page(10222),
        "https://www.tiktok.com/@fine": profile_page(0, {"id": "3", "secUid": "MS4wFine",
                                                         "uniqueId": "fine", "privateAccount": False}),
    })
    assert ah.check_booking("tiktok", "@Nobody")["label"] == "not_found"
    assert "private" in ah.check_booking("tiktok", "shy")["message"]
    assert ah.check_booking("tiktok", "fine")["label"] == "ok"
    assert _identity("fine")["sec_uid"] == "MS4wFine"
    flags = ah.account_flags([("tiktok", "nobody"), ("tiktok", "shy"), ("tiktok", "fine")])
    assert set(flags) == {("tiktok", "nobody"), ("tiktok", "shy")}


def test_booking_check_on_a_blocked_host_leaves_it_for_the_scraper(store):
    # conftest's offline stub stands in for Railway, which TikTok blocks.
    assert ah.check_booking("tiktok", "someone")["label"] == "unchecked"
    assert ah.account_flags([("tiktok", "someone")]) == {}


# ── scheduler wiring ─────────────────────────────────────────────────

def test_campaign_refresh_counts_healed_accounts_and_reports_tiers(monkeypatch, store):
    from campaign_manager.services import scheduler

    _book(store, "su4vi3d")
    post = _hold_post(store, "su4vi3d", 7713027040810781974)
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@su4vi3d": profile_page(10221),
        post: post_page("rawdinii", "7500333336273060886", SEC_OLD),
    })

    def scrape(account, **kwargs):
        if not kwargs.get("source"):
            raise TikTokScrapeError("profile_hidden")
        kwargs["identity"].update(current_handle="rawdinii")
        return [{"url": "https://www.tiktok.com/@rawdinii/video/1", "account": "@su4vi3d",
                 "timestamp": datetime(2026, 12, 16)}]

    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (scrape, None))
    monkeypatch.setattr("random.uniform", lambda *_a: 0.0)
    seen = {}

    def refresh(slug, meta, shared_videos=None, **_kwargs):
        seen.update(shared_videos)
        return {"new_matches": 0, "total_matches": 0, "videos_checked": 1}

    saved = {}
    monkeypatch.setattr(scheduler, "_refresh_single_campaign", refresh)
    monkeypatch.setattr(scheduler._db, "finish_cron_log", lambda _id, state, summary: saved.update(summary=summary))
    monkeypatch.setattr(scheduler._db, "get_cron_log_by_id", lambda _id: None)
    for name in ("_post_campaign_refresh_slack", "_post_new_matches_digest_slack"):
        monkeypatch.setattr(scheduler, name, lambda *_a: None)
    monkeypatch.setattr(scheduler, "_post_active_sounds_slack", lambda: None)
    monkeypatch.setattr(
        "campaign_manager.services.tides_tracker.auto_track_submitted_videos",
        lambda **_kw: SimpleNamespace(trackers_polled=0, trackers_failed=0,
                                      submission_ids_found=0, queue_rows_auto_tracked=0),
    )
    result = scheduler._run_campaign_refresh(None, None, SimpleNamespace(assert_held=lambda: None), 7)
    summary = result["summary"]
    assert summary["scrape_outcome_counts"] == {"ok": 1, "empty": 0, "error": 0}
    assert summary["account_reads"]["tiktok:su4vi3d"]["tier"] == "ytdlp_id"
    assert summary["account_tiers"] == {"ytdlp_id": 1}
    assert summary["renamed_accounts"][0]["current"] == "rawdinii"
    assert summary["self_heal_errors"] == []
    assert "identity" not in summary["scrape_outcomes"]["su4vi3d"]
    assert seen["su4vi3d"][0]["url"].endswith("/video/1")


def test_account_alert_names_account_reason_and_next_step(monkeypatch):
    from campaign_manager.services import scheduler

    sent = []
    monkeypatch.setattr(scheduler, "_get_slack_client",
                        lambda: SimpleNamespace(chat_postMessage=lambda **kw: sent.append(kw["text"])))
    monkeypatch.setenv("SLACK_CRON_CHANNEL", "C1")
    ok = scheduler._post_account_alerts_slack({"new_alerts": [{
        "platform": "tiktok", "account": "@gone", "reason": "deleted", "label": "deleted",
        "next_step": "Replace this creator. The TikTok account @gone was deleted or banned.",
        "campaigns": ["live"],
    }], "phone_queue": {"stuck": False}}, [])
    assert ok is True
    assert "@gone (TT, deleted): Replace this creator." in sent[0] and "Campaigns: live" in sent[0]
