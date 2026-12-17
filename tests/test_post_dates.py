"""FAILURES #5: one parse boundary for post times; a mass date failure is loud."""
from datetime import date, datetime, timezone

from campaign_manager.utils.helpers import post_datetime, video_post_date


def test_every_post_time_shape_parses():
    expect = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    epoch = int(expect.timestamp())
    assert post_datetime(epoch) == expect
    assert post_datetime(epoch * 1000) == expect
    assert post_datetime(str(epoch)) == expect
    assert post_datetime("2026-12-10T15:00:00Z") == expect
    assert post_datetime("2026-12-10T10:00:00-05:00") == expect
    assert post_datetime(date(2026, 12, 10)).date() == date(2026, 12, 10)
    assert post_datetime("20261210").date() == date(2026, 12, 10)
    for junk in (None, "", "soon", True, -5):
        assert post_datetime(junk) is None


def test_post_dates_that_used_to_be_dropped_now_count():
    assert video_post_date({"timestamp": 1797519600}) == date(2026, 12, 17)
    assert video_post_date({"timestamp": "1797519600"}) == date(2026, 12, 17)
    assert video_post_date({"timestamp": date(2026, 12, 10)}) == date(2026, 12, 10)


def test_one_post_gets_one_day_whatever_shape_its_time_has():
    # 00:30 UTC on 03-01 is still 02-28 in New York; every shape says 03-01.
    iso = "2026-03-01T00:30:00+00:00"
    epoch = int(datetime.fromisoformat(iso).timestamp())
    days = {video_post_date({"timestamp": iso}), video_post_date({"timestamp": epoch}),
            video_post_date({"timestamp": str(epoch * 1000)}), video_post_date({"upload_date": "20260301"})}
    assert days == {date(2026, 3, 1)}


def test_dates_that_always_parsed_keep_their_day():
    assert video_post_date({"timestamp": "2026-12-01T02:00:00+00:00"}) == date(2026, 12, 1)
    assert video_post_date({"timestamp": datetime(2026, 12, 1, 23, 30)}) == date(2026, 12, 1)
    assert video_post_date({"upload_date": "20261201"}) == date(2026, 12, 1)


def test_run_flags_a_mass_date_failure(monkeypatch, app):
    from types import SimpleNamespace
    from campaign_manager.services import scheduler

    def refresh(slug, meta, **_kw):
        return {"new_matches": 0, "total_matches": 0, "videos_checked": 0,
                "fetched_videos": 40, "undated_videos": 39}

    monkeypatch.setattr(scheduler._db, "list_campaigns", lambda **_kw: [{"slug": "c", "completion_status": "booked"}])
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: [])
    monkeypatch.setattr(scheduler, "_refresh_single_campaign", refresh)
    saved = {}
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
    summary = scheduler._run_campaign_refresh(None, None, SimpleNamespace(assert_held=lambda: None), 7)["summary"]
    assert summary["degraded"] is True and summary["undated_videos"] == 39
    assert any("no readable post date" in e for e in summary["errors"])
