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
    AccountIdentity, Campaign, Creator, MatchedVideo,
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

@pytest.fixture(autouse=True)
def _no_phone_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("BURNER_FALLBACK_HOME", str(tmp_path / "no-phone"))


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
        # Following a rename never books the new handle: still one row, the booked one.
        assert s.query(Creator).count() == 1
        assert s.query(Creator).filter_by(username="rawdinii").count() == 0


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


NO_PHONE_VERDICT = {"present": True, "line": "burner-fallback 0/1, queued 0", "stuck": False,
                    "stopped": False, "gone": []}


def test_one_logged_out_not_found_is_never_a_verdict(monkeypatch, store):
    # TikTok served 10221 for @thoughtswithred to a blocked host while the
    # account was live. Without a second vantage it stays unconfirmed.
    _book(store, "gone")
    post = _hold_post(store, "gone", 1)
    fake_web(monkeypatch, {"https://www.tiktok.com/@gone": profile_page(10221), post: (404, "")})
    result = ah.heal_tiktok({"gone": _failed("profile_hidden")}, {}, scrape_fn=no_apify,
                            apify_fn=lambda _h: {}, phone=NO_PHONE_VERDICT)
    assert result.reads["gone"]["label"] == "unconfirmed_not_found"
    assert result.reads["gone"]["status"] == "pending_phone"
    assert "double-checks" in result.reads["gone"]["next_step"]
    assert ah.watchdog({"tiktok": ["gone"]}, phone=NO_PHONE_VERDICT)["new_alerts"] == []


def test_deleted_needs_web_apify_and_phone_then_escalates_once_and_clears(monkeypatch, store):
    _book(store, "gone")
    post = _hold_post(store, "gone", 1)
    fake_web(monkeypatch, {"https://www.tiktok.com/@gone": profile_page(10221), post: (404, "")})
    phone = dict(NO_PHONE_VERDICT, gone=["gone"])
    sent = []
    result = ah.heal_tiktok({"gone": _failed("profile_hidden")}, {}, scrape_fn=no_apify,
                            apify_fn=lambda h: sent.append(h) or {}, phone=phone)
    assert sent == [["gone"]]  # Apify was the second vantage before the verdict
    assert result.reads["gone"]["label"] == "deleted" and result.reads["gone"]["status"] == "failed"
    assert "Replace this creator" in result.reads["gone"]["next_step"]

    first = ah.watchdog({"tiktok": ["gone"]}, {("tiktok", "gone"): ["live"]}, phone=phone)
    assert [(a["account"], a["reason"], a["campaigns"]) for a in first["new_alerts"]] == [
        ("@gone", "deleted", ["live"])]
    assert "Replace this creator" in first["new_alerts"][0]["next_step"]
    second = ah.watchdog({"tiktok": ["gone"]}, phone=phone)
    assert second["new_alerts"] == [] and len(second["open_alerts"]) == 1

    ah.record_read_ok("tiktok", "gone", "ytdlp")
    third = ah.watchdog({"tiktok": ["gone"]}, phone=phone)
    assert third["open_alerts"] == [] and _identity("gone")["escalated_label"] == ""


def test_phone_verdict_never_overrides_a_read_by_id(monkeypatch, store):
    # The phone parked @su4vi3d as gone (app search finds no exact match),
    # but the account was renamed: the read by id wins and nothing escalates.
    post = _hold_post(store, "su4vi3d", 7713027040810781974)
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@su4vi3d": profile_page(10221),
        post: post_page("rawdinii", "7500333336273060886", SEC_OLD),
    })

    def scrape(account, **kwargs):
        kwargs["identity"].update(current_handle="rawdinii")
        return []

    phone = dict(NO_PHONE_VERDICT, gone=["su4vi3d"])
    result = ah.heal_tiktok({"su4vi3d": _failed("profile_hidden")}, {}, scrape_fn=scrape,
                            apify_fn=no_apify, phone=phone)
    assert result.reads["su4vi3d"]["label"] == "renamed"
    assert ah.watchdog({"tiktok": ["su4vi3d"]}, phone=phone)["open_alerts"] == []


def test_post_author_alone_does_not_rename(monkeypatch, store):
    # A post page names a new author, but the read by id fails: no rename is
    # recorded and no note is written.
    _book(store, "old")
    post = _hold_post(store, "old", 5)
    fake_web(monkeypatch, {"https://www.tiktok.com/@old": profile_page(10221),
                           post: post_page("new", "9", SEC_OLD)})

    def scrape(account, **kwargs):
        raise TikTokScrapeError("blocked")

    result = ah.heal_tiktok({"old": _failed("profile_hidden")}, {}, scrape_fn=scrape,
                            apify_fn=lambda _h: {}, phone=NO_PHONE_VERDICT)
    assert result.reads["old"]["status"] == "pending_phone" and result.renamed == []
    with db.get_session() as s:
        assert s.query(Creator).filter_by(username="old").one().notes == ""


def test_stale_account_escalates_after_24h_with_its_next_step(store):
    long_ago = ah._now() - timedelta(hours=30)
    ah.record_failure("tiktok", "shy", "private", now=long_ago)
    [alert] = ah.watchdog({"tiktok": ["shy"]}, phone=NO_PHONE_VERDICT)["new_alerts"]
    assert alert["reason"] == "private" and "make the account public" in alert["next_step"]


def test_stale_account_names_a_stopped_phone_tier(store):
    long_ago = ah._now() - timedelta(hours=30)
    ah.record_failure("tiktok", "wait", "blocked", now=long_ago)
    phone = dict(NO_PHONE_VERDICT, stopped=True, line="burner-fallback 0/1, queued 1 STOPPED (see STOPPED)")
    [alert] = ah.watchdog({"tiktok": ["wait"]}, phone=phone)["new_alerts"]
    assert "phone fallback running again" in alert["next_step"] and "STOPPED" in alert["next_step"]


def test_recent_failure_is_waiting_not_alerting(store):
    ah.record_failure("tiktok", "fresh", "blocked")
    watch = ah.watchdog({"tiktok": ["fresh"]}, phone=NO_PHONE_VERDICT)
    assert watch["new_alerts"] == [] and watch["waiting_on_automatic_steps"] == 1


def test_phone_tier_state_reads_the_workers_files(monkeypatch, tmp_path):
    monkeypatch.setenv("BURNER_FALLBACK_HOME", str(tmp_path))
    assert ah.phone_tier_state() == {"present": False, "line": "", "stuck": False,
                                     "stopped": False, "gone": []}
    (tmp_path / "status.line").write_text(
        "burner-fallback 0/1, queued 2, oldest pending 40 min, last wake 10:00 ET STUCK\n")
    (tmp_path / "state.json").write_text(json.dumps({"gone": {"@Su4vi3d": "2026-12-24", "x": "2026-12-24"}}))
    state = ah.phone_tier_state()
    assert state["present"] and state["stuck"] and not state["stopped"]
    assert state["gone"] == ["su4vi3d", "x"]
    (tmp_path / "state.json").write_text("not json")
    assert ah.phone_tier_state()["gone"] == []


def test_transient_failures_go_to_apify_with_a_cap_then_the_phone(monkeypatch, store):
    monkeypatch.setenv("APIFY_FALLBACK_MAX_ACCOUNTS", "1")
    fake_web(monkeypatch, {"https://www.tiktok.com/@a": (403, ""), "https://www.tiktok.com/@b": (429, "")})
    sent = []

    def apify(handles):
        sent.append(list(handles))
        return {"a": [{"url": "https://www.tiktok.com/@a/video/5", "account": "@a"}]}

    outcomes = {"a": _failed("blocked"), "b": _failed("rate_limited")}
    shared = {}
    result = ah.heal_tiktok(outcomes, shared, scrape_fn=no_apify, apify_fn=apify, phone=NO_PHONE_VERDICT)
    assert sent == [["a"]]  # only missed accounts, never more than the cap
    assert result.reads["a"]["tier"] == "apify" and outcomes["a"]["status"] == "ok"
    assert result.reads["b"]["status"] == "pending_phone" and result.apify_skipped_cap == 1
    assert outcomes["b"]["error"] == "source_fetch_failed:rate_limited"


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
    # The phone tier still gets it: it reads the run report, not the database.
    assert result.reads["x"]["status"] == "pending_phone"
    assert any(e.startswith("load identities") for e in result.errors)


# ── booking-time check ───────────────────────────────────────────────

def test_booking_check_flags_missing_and_private_accounts(monkeypatch, store):
    fake_web(monkeypatch, {
        "https://www.tiktok.com/@nobody": profile_page(10221),
        "https://www.tiktok.com/@shy": profile_page(0, {"id": "4", "secUid": "MS4wShy",
                                                        "uniqueId": "shy", "privateAccount": True}),
        "https://www.tiktok.com/@fine": profile_page(0, {"id": "3", "secUid": "MS4wFine",
                                                         "uniqueId": "fine", "privateAccount": False}),
    })
    assert ah.check_booking("tiktok", "@Nobody")["label"] == "unconfirmed_not_found"
    assert "private" in ah.check_booking("tiktok", "shy")["message"]
    assert _identity("shy")["label"] == "private"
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
    assert not any(str(e).startswith("@su4vi3d") for e in summary["errors"])
    assert summary["phone_tier_handles"] == []
    assert seen["su4vi3d"][0]["url"].endswith("/video/1")


def test_account_alert_names_account_reason_and_next_step(monkeypatch):
    from campaign_manager.services import scheduler

    sent = []
    monkeypatch.setattr(scheduler, "_get_slack_client",
                        lambda: SimpleNamespace(chat_postMessage=lambda **kw: sent.append(kw["text"])))
    monkeypatch.setenv("SLACK_CRON_CHANNEL", "C1")
    ok = scheduler._post_account_alerts_slack({"new_alerts": [{
        "platform": "tiktok", "account": "@gone", "reason": "deleted",
        "next_step": "Replace this creator. The TikTok account @gone was deleted or banned.",
        "campaigns": ["live"],
    }]}, [])
    assert ok is True
    assert "@gone (TT, deleted): Replace this creator." in sent[0] and "Campaigns: live" in sent[0]


def test_mass_outage_probes_are_bounded(monkeypatch, store):
    monkeypatch.setattr(ah, "HEAL_MAX_PROBES", 2)
    calls = fake_web(monkeypatch, {f"https://www.tiktok.com/@u{n}": (403, "") for n in range(5)})
    result = ah.heal_tiktok({f"u{n}": _failed("blocked") for n in range(5)}, {},
                            scrape_fn=no_apify, apify_fn=lambda _h: {}, phone=NO_PHONE_VERDICT)
    assert len(calls) == 2 and result.budget_skipped == 3
    assert {r["status"] for r in result.reads.values()} == {"pending_phone"}


def test_dead_newest_posts_do_not_hide_an_older_answer(monkeypatch):
    urls = [f"https://www.tiktok.com/@old/video/{n}" for n in range(5)]
    pages = {u: (404, "") for u in urls[:3]}
    pages[urls[3]] = post_page("new", "9", SEC_OLD)
    fake_web(monkeypatch, pages)
    assert ah.resolve_from_posts(urls).current_handle == "new"


def test_reused_handle_without_sec_uid_follows_only_a_post_by_the_same_id(monkeypatch, store):
    ah.record_read_ok("tiktok", "swap", "ytdlp", user_id="111", current_handle="swap")
    post = _hold_post(store, "swap", 42)
    outcomes = {"swap": {"status": "ok", "video_count": 1, "error": None,
                         "identity": {"user_id": "222", "sec_uid": "MS4wStranger"}}}
    fake_web(monkeypatch, {post: post_page("swap_new", "111", "MS4wOriginal")})
    used = []

    def scrape(account, **kwargs):
        used.append(kwargs["source"])
        kwargs["identity"].update(current_handle="swap_new")
        return []

    ah.heal_tiktok(outcomes, {}, scrape_fn=scrape, apify_fn=no_apify, phone=NO_PHONE_VERDICT)
    assert used == ["tiktokuser:MS4wOriginal"]


def test_reused_handle_with_no_way_back_never_reads_the_stranger(monkeypatch, store):
    ah.record_read_ok("tiktok", "swap", "ytdlp", user_id="111", current_handle="swap")
    outcomes = {"swap": {"status": "ok", "video_count": 1, "error": None,
                         "identity": {"user_id": "222", "sec_uid": "MS4wStranger"}}}
    shared = {"swap": [{"url": "https://www.tiktok.com/@swap/video/9"}]}
    fake_web(monkeypatch, {})
    result = ah.heal_tiktok(outcomes, shared, scrape_fn=no_apify, apify_fn=no_apify, phone=NO_PHONE_VERDICT)
    assert "swap" not in shared
    assert result.reads["swap"]["label"] == "handle_reused"
    assert result.reads["swap"]["status"] == "failed"
    # Not in the "source_fetch_failed:" form the phone tier opens by handle.
    assert outcomes["swap"]["error"] == "handle_reused_needs_new_handle"
    [alert] = ah.watchdog({"tiktok": ["swap"]}, phone=NO_PHONE_VERDICT)["new_alerts"]
    assert "new handle" in alert["next_step"]


def test_apify_outage_is_not_recorded_as_no_posts(monkeypatch, store):
    from campaign_manager.services.apify_scraper import ApifyTikTokError

    def down(_handles):
        raise ApifyTikTokError("apify_token_missing")

    fake_web(monkeypatch, {"https://www.tiktok.com/@a": (403, "")})
    result = ah.heal_tiktok({"a": _failed("blocked")}, {}, scrape_fn=no_apify, apify_fn=down,
                            phone=NO_PHONE_VERDICT)
    assert result.errors == ["apify tier: apify_token_missing"]
    with db.get_session() as s:
        detail = s.query(AccountIdentity).filter_by(handle="a").one().label_detail
    assert "apify unavailable: apify_token_missing" in detail and "no posts" not in detail


def test_watchdog_ignores_accounts_whose_last_read_was_fine(store):
    ah.record_read_ok("tiktok", "quiet", "ytdlp", now=ah._now() - timedelta(hours=30))
    assert ah.watchdog({"tiktok": ["quiet"]}, phone=NO_PHONE_VERDICT)["open_alerts"] == []


def test_booking_probe_never_downgrades_what_reads_proved(monkeypatch, store):
    ah.record_read_ok("tiktok", "su4vi3d", "ytdlp_id", user_id="7", sec_uid="MS4wX",
                      current_handle="rawdinii")
    fake_web(monkeypatch, {"https://www.tiktok.com/@su4vi3d": profile_page(10221)})
    ah.check_booking("tiktok", "su4vi3d")
    assert _identity("su4vi3d")["label"] == "renamed"


def test_read_by_id_without_uploader_still_stores_a_public_url(monkeypatch):
    import subprocess
    from src.scrapers import master_tracker

    row = {"url": f"https://www.tiktok.com/@{SEC_OLD}/video/77", "timestamp": 1797519600}
    monkeypatch.setattr(master_tracker, "enrich_videos_with_sound_ids", lambda *_a: {"ok": 0, "total": 0})
    monkeypatch.setattr(master_tracker.subprocess, "run", lambda cmd, **_kw: subprocess.CompletedProcess(
        cmd, 0, stdout=json.dumps(row), stderr=""))
    [video] = master_tracker.scrape_tiktok_account("@booked", use_cache=False, source=f"tiktokuser:{SEC_OLD}")
    assert video["url"] == "https://www.tiktok.com/@booked/video/77" and video["account"] == "@booked"


def test_stale_unchecked_account_gets_an_action_not_none_yet():
    assert not ah.next_step("unchecked", "x", stale=True).startswith("None")


def _quiet_refresh(monkeypatch, scheduler, scrape):
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (scrape, None))
    monkeypatch.setattr("random.uniform", lambda *_a: 0.0)
    saved = {}
    monkeypatch.setattr(scheduler, "_refresh_single_campaign",
                        lambda slug, meta, shared_videos=None, **_kw:
                        {"new_matches": 0, "total_matches": 0, "videos_checked": 0})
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
    return scheduler._run_campaign_refresh(None, None, SimpleNamespace(assert_held=lambda: None), 7)


def test_railway_refresh_skips_tiktok_instead_of_failing_every_account(monkeypatch, store):
    from campaign_manager.services import scheduler

    for n in range(8):
        _book(store, f"creator{n}")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.delenv("TIKTOK_FETCH_ENABLED", raising=False)
    calls = []

    def scrape(account, **_kw):
        calls.append(account)
        raise TikTokScrapeError("blocked")

    summary = _quiet_refresh(monkeypatch, scheduler, scrape)["summary"]
    assert calls == []
    assert summary["tiktok_fetch"] == "skipped_on_this_host"
    assert summary["degraded"] is False
    assert not any(str(e).startswith("@") for e in summary["errors"])
    assert summary["account_watchdog"]["new_alerts"] == []


def test_tiktok_fetch_switch():
    from campaign_manager.services.scheduler import _tiktok_fetch_enabled
    import os

    env = dict(os.environ)
    try:
        for k in ("RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID", "TIKTOK_FETCH_ENABLED"):
            os.environ.pop(k, None)
        assert _tiktok_fetch_enabled()
        os.environ["RAILWAY_PROJECT_ID"] = "x"
        assert not _tiktok_fetch_enabled()
        os.environ["TIKTOK_FETCH_ENABLED"] = "1"
        assert _tiktok_fetch_enabled()
        os.environ.pop("RAILWAY_PROJECT_ID")
        os.environ["TIKTOK_FETCH_ENABLED"] = "0"
        assert not _tiktok_fetch_enabled()
    finally:
        os.environ.clear()
        os.environ.update(env)
