"""Tracker email self-healing: the job finds the client's address and the
tracker on its own, waits out provider outages, and says when it last woke."""
from __future__ import annotations

from datetime import datetime, timedelta

import requests

from campaign_manager.models import Campaign, CronLog
from campaign_manager.services import tracker_client_email as tce
from campaign_manager.services.tidestracker import TidesTrackerError

SINCE = datetime(2026, 12, 17, 16, 53)
NEW = SINCE + timedelta(hours=1)


def _cfg(**over):
    base = dict(
        since=SINCE, from_address="noreply@example.test", from_name="Rising Tides",
        reply_to="", account_id="acct", api_token="tok", max_attempts=5,
    )
    base.update(over)
    return tce.EmailConfig(**base)


class Clock:
    def __init__(self, start):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class Sender:
    def __init__(self, fail_times=0):
        self.calls, self.fail_times = [], fail_times

    def __call__(self, message, cfg):
        self.calls.append(message)
        if len(self.calls) <= self.fail_times:
            raise tce.SendFailed("HTTP 429: slow down")
        return {"delivered": [message["to"]]}


def _add(db, slug="c1", *, email="", tracker_id="uuid-1", page="page-1",
         cobrand="https://share.cobrand.com/x", created=NEW, artist="Artist", song="Song"):
    with db.get_session() as s:
        s.add(Campaign(
            slug=slug, title=f"{artist} - {song}", artist=artist, song=song,
            client_email=email, tracker_campaign_id=tracker_id, notion_page_id=page,
            cobrand_share_url=cobrand, created_at=created, start_date=created.date().isoformat(),
        ))
        s.commit()


def _get(db, slug="c1"):
    with db.get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).one()
        s.expunge(c)
        return c


def _heal(**over):
    """heal_missing_pieces with the outside services replaced."""
    def heal(cfg, now=None):
        kw = dict(
            page_fields=lambda pid: {"client_email": ""},
            crm_entries=lambda: [],
            make_tracker=lambda c: (_ for _ in ()).throw(AssertionError("no tracker expected")),
        )
        kw.update(over)
        return tce.heal_missing_pieces(cfg, now=now, **kw)
    return heal


# --- client email -----------------------------------------------------------

def test_client_email_is_filled_from_the_notion_page_and_sent_in_the_same_pass(db):
    _add(db)
    send = Sender()
    pages = []
    heal = _heal(page_fields=lambda pid: pages.append(pid) or {"client_email": "Label@Example.com"})
    out = tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert out["sent"] == 1 and pages == ["page-1"]
    assert send.calls[0]["to"] == "Label@Example.com"
    assert _get(db).client_email == "Label@Example.com"


def test_empty_contact_waits_with_a_note_then_sends_when_notion_is_filled(db):
    _add(db)
    contact = {"client_email": ""}
    send = Sender()
    heal = _heal(page_fields=lambda pid: dict(contact))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    c = _get(db)
    assert send.calls == []
    assert c.tracker_email_error.startswith("waiting for: client email (Key Contact Email is empty")
    contact["client_email"] = "a@label.com, b@label.com"  # someone fills Notion later
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert [m["to"] for m in send.calls] == ["a@label.com"]
    assert _get(db).tracker_email_error is None


def test_unreadable_notion_page_is_retried_next_tick(db):
    _add(db)
    answers = iter([None, {"client_email": "x@label.com"}])
    send = Sender()
    heal = _heal(page_fields=lambda pid: next(answers))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert "could not be read" in _get(db).tracker_email_error
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert len(send.calls) == 1


def test_campaign_without_a_notion_page_uses_the_one_matching_crm_entry(db):
    _add(db, page=None, artist="Monaleo", song="Parking Lot Pimpin (Dance)")
    entry = {"page_id": "p9", "artist": "Monaleo", "song": "Parking Lot Pimpin",
             "email": "mgr@label.com", "start": NEW.date().isoformat(), "created": ""}
    other = {**entry, "artist": "Someone Else", "email": "no@else.com"}
    send = Sender()
    heal = _heal(crm_entries=lambda: [entry, other])
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert [m["to"] for m in send.calls] == ["mgr@label.com"]


def test_two_crm_entries_with_different_addresses_are_never_guessed(db):
    _add(db, page=None)
    a = {"page_id": "p1", "artist": "Artist", "song": "Song", "email": "one@a.com",
         "start": NEW.date().isoformat(), "created": ""}
    b = {**a, "page_id": "p2", "email": "two@b.com"}
    send = Sender()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(crm_entries=lambda: [a, b]),
                               now=Clock(NEW))
    assert send.calls == []
    assert "no single CRM entry matches" in _get(db).tracker_email_error


def test_campaigns_from_before_switch_on_are_never_filled_or_emailed(db):
    _add(db, created=SINCE - timedelta(minutes=1))
    send = Sender()
    pages = []
    heal = _heal(page_fields=lambda pid: pages.append(pid) or {"client_email": "x@label.com"})
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=Clock(NEW))
    assert pages == [] and send.calls == []
    assert _get(db).client_email == ""


def test_campaigns_older_than_the_heal_window_are_no_longer_looked_up(db):
    _add(db)
    pages = []
    heal = _heal(page_fields=lambda pid: pages.append(pid) or {"client_email": ""})
    tce.run_tracker_email_pass(cfg=_cfg(), send=Sender(), heal=heal, now=Clock(NEW + timedelta(days=31)))
    assert pages == []


# --- tracker ----------------------------------------------------------------

def test_missing_tracker_is_made_after_the_grace_period_exactly_once(db):
    _add(db, email="c@label.com", tracker_id=None)
    made = []
    heal = _heal(make_tracker=lambda c: made.append(c.slug) or ("uuid-new", ""))
    send = Sender()
    clock = Clock(NEW + timedelta(minutes=5))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    assert made == [] and "giving the intake job time" in _get(db).tracker_email_error
    clock.advance(minutes=30)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    assert made == ["c1"]
    assert len(send.calls) == 1 and "uuid-new" in send.calls[0]["text"]


def test_tracker_service_refusal_is_retried_next_tick(db):
    _add(db, email="c@label.com", tracker_id=None)
    results = iter([TidesTrackerError("service down"), ("uuid-2", "")])

    def make(c):
        r = next(results)
        if isinstance(r, Exception):
            raise r
        return r

    send = Sender()
    clock = Clock(NEW + timedelta(hours=1))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=make), now=clock)
    assert "making it failed: service down" in _get(db).tracker_email_error
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=make), now=clock)
    assert len(send.calls) == 1


def test_unexpected_tracker_error_releases_the_claim_too(db):
    _add(db, email="c@label.com", tracker_id=None)
    results = iter([KeyError("id"), ("uuid-3", "")])

    def make(c):
        r = next(results)
        if isinstance(r, Exception):
            raise r
        return r

    send = Sender()
    clock = Clock(NEW + timedelta(hours=1))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=make), now=clock)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=make), now=clock)
    assert len(send.calls) == 1 and "uuid-3" in send.calls[0]["text"]


def test_tracker_claim_left_by_a_dead_process_is_taken_over(db):
    _add(db, email="c@label.com", tracker_id=None)
    clock = Clock(NEW + timedelta(hours=1))
    with db.get_session() as s:  # the hub restarted between the claim and the answer
        s.query(Campaign).update({Campaign.tracker_autocreate_at: clock()})
        s.commit()
    made = []
    heal = _heal(make_tracker=lambda c: made.append(c.slug) or ("uuid-4", ""))
    send = Sender()
    clock.advance(minutes=20)  # may still be working: leave it
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    assert made == [] and "did not finish" in _get(db).tracker_email_error
    clock.advance(minutes=11)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    assert made == ["c1"]
    assert len(send.calls) == 1 and "uuid-4" in send.calls[0]["text"]


def test_unreadable_crm_is_read_once_per_tick(db):
    _add(db, "a1", page=None)
    _add(db, "a2", page=None, artist="Other")
    reads = []
    heal = _heal(crm_entries=lambda: reads.append(1))  # returns None: unreadable
    tce.run_tracker_email_pass(cfg=_cfg(), send=Sender(), heal=heal, now=Clock(NEW))
    assert reads == [1]
    assert "could not be read" in _get(db, "a1").tracker_email_error


def test_no_cobrand_link_is_named_as_the_missing_piece(db):
    _add(db, email="c@label.com", tracker_id=None, cobrand="")
    tce.run_tracker_email_pass(cfg=_cfg(), send=Sender(), heal=_heal(),
                               now=Clock(NEW + timedelta(hours=2)))
    assert "no Cobrand share link" in _get(db).tracker_email_error


# --- sending ----------------------------------------------------------------

def test_failed_send_backs_off_instead_of_retrying_every_tick(db):
    _add(db, email="c@label.com")
    send = Sender(fail_times=2)
    clock = Clock(NEW)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)       # fail 1 -> wait 10 min
    clock.advance(minutes=5)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)
    assert len(send.calls) == 1
    clock.advance(minutes=6)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)       # fail 2 -> wait 20 min
    clock.advance(minutes=15)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)
    assert len(send.calls) == 2
    clock.advance(minutes=6)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)       # sent
    assert len(send.calls) == 3
    assert _get(db).tracker_email_sent_at is not None


def test_heal_crash_does_not_stop_ready_emails(db):
    _add(db, email="c@label.com")
    send = Sender()

    def broken(cfg, now=None):
        raise RuntimeError("notion is down")

    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=broken, now=Clock(NEW))["sent"] == 1


def test_scheduler_call_heals_by_default(db, monkeypatch):
    for k, v in {"TRACKER_EMAIL_ENABLED": "true", "TRACKER_EMAIL_SINCE": SINCE.isoformat(),
                 "TRACKER_EMAIL_FROM": "noreply@example.test", "CLOUDFLARE_ACCOUNT_ID": "a",
                 "CLOUDFLARE_EMAIL_API_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    calls = []
    monkeypatch.setattr(tce, "heal_missing_pieces", lambda cfg, now=None: calls.append(1) or {})
    monkeypatch.setattr(tce, "cloudflare_send", lambda m, c: {"delivered": [m["to"]]})
    tce.run_tracker_email_pass()
    assert calls == [1]


def test_every_tick_rewrites_one_heartbeat_row(db):
    clock = Clock(NEW)
    tce.run_tracker_email_pass(cfg=_cfg(), send=Sender(), now=clock)
    clock.advance(minutes=10)
    tce.run_tracker_email_pass(cfg=_cfg(), send=Sender(), now=clock)
    with db.get_session() as s:
        rows = s.query(CronLog).filter_by(job_type="tracker_email").all()
        assert len(rows) == 1
        assert rows[0].started_at == clock.t
        assert rows[0].summary["sent"] == 0


def test_first_address():
    assert tce.first_address(" A@b.com ") == "A@b.com"
    assert tce.first_address("x; <y@z.io>, q@r.com") == "y@z.io"
    assert tce.first_address("not an email") == ""
    assert tce.first_address(None) == ""


def test_notion_page_fields_carry_the_key_contact_email(monkeypatch):
    from campaign_manager.services import notion

    class R:
        status_code = 200

        def json(self):
            return {"properties": {"Key Contact Email": {"type": "email", "email": " m@label.com "}}}

    monkeypatch.setattr(notion, "_get_api_key", lambda: "k")
    monkeypatch.setattr(notion.requests, "get", lambda *a, **k: R())
    assert notion.fetch_page_campaign_fields("p1")["client_email"] == "m@label.com"


def test_command_line_pass_runs_in_utc_whatever_the_machine_clock(monkeypatch):
    import time
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    for k, v in {"TRACKER_EMAIL_ENABLED": "true", "TRACKER_EMAIL_SINCE": "2026-12-17T16:53:00+00:00",
                 "TRACKER_EMAIL_FROM": "noreply@example.test", "CLOUDFLARE_ACCOUNT_ID": "a",
                 "CLOUDFLARE_EMAIL_API_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    seen = []
    monkeypatch.setattr(tce._db, "init", lambda *a, **k: True)
    monkeypatch.setattr(tce, "run_tracker_email_pass", lambda: seen.append(tce.load_config().since) or {})
    try:
        assert tce.main() == 0
        assert seen == [datetime(2026, 12, 17, 16, 53)]  # not 11:53 Eastern
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


# --- tracker already exists on TidesTracker ---------------------------------
# The intake job can make the tracker and then fail to save it on the campaign. Asking again gets
# "409: this Cobrand promotion is already tracked" with the existing tracker in the reply. The job
# must take that tracker (when no other campaign uses it) instead of waiting for it forever.

EXISTING = "9f1c2d3e-0000-4000-8000-00000000abcd"


def _tracker_409(monkeypatch, existing=EXISTING):
    from unittest.mock import MagicMock
    from campaign_manager.services import tidestracker

    resp = MagicMock()
    resp.status_code = 409
    resp.json.return_value = {
        "error": "This Cobrand promotion is already tracked as \"Artist - Song\"",
        "existing": {"id": existing, "name": "Artist - Song", "slug": "c1"},
    }
    resp.raise_for_status.side_effect = requests.HTTPError("409 Client Error: Conflict")
    posts = []
    monkeypatch.setattr(tidestracker, "_config",
                        lambda: ("https://tracker.test/api", "key", "https://risingtides-tracker.com"))
    monkeypatch.setattr(tidestracker._requests, "post", lambda *a, **kw: posts.append(kw) or resp)
    return posts


def test_already_tracked_promotion_reuses_the_existing_tracker_and_sends(db, monkeypatch):
    _add(db, email="c@label.com", tracker_id=None)
    posts = _tracker_409(monkeypatch)
    send = Sender()
    clock = Clock(NEW + timedelta(hours=1))
    heal = _heal(make_tracker=tce._create_tracker)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    c = _get(db)
    assert len(posts) == 1
    assert c.tracker_campaign_id == EXISTING
    assert c.tracker_url == "https://risingtides-tracker.com/" + EXISTING
    assert len(send.calls) == 1 and EXISTING in send.calls[0]["text"]
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=heal, now=clock)
    assert len(send.calls) == 1 and len(posts) == 1


def test_already_tracked_promotion_used_by_another_campaign_is_not_taken(db, monkeypatch):
    _add(db, "other", email="x@label.com", tracker_id=EXISTING, page="page-2")
    _add(db, email="c@label.com", tracker_id=None)
    _tracker_409(monkeypatch)
    send = Sender()
    clock = Clock(NEW + timedelta(hours=1))
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=tce._create_tracker), now=clock)
    c = _get(db)
    assert not c.tracker_campaign_id
    assert "other" in c.tracker_email_error and "already tracked" in c.tracker_email_error
    assert not any(m["to"] == "c@label.com" for m in send.calls)
    assert c.tracker_autocreate_at is None  # claim released: tried again next tick


# --- the job runs outside the Flask app ---------------------------------------
# The scheduler thread and the Studio's second executor have no Flask app context. Making the tracker read its
# settings from current_app, so every auto-made tracker failed with "Working outside of application context"
# (drill 12-17, campaign 597). The settings come from the same environment variables the app config reads.

def test_tracker_is_made_outside_the_flask_app(db, monkeypatch):
    from unittest.mock import MagicMock
    from campaign_manager.services import tidestracker

    resp = MagicMock()
    resp.status_code = 201
    resp.json.return_value = {"campaign": {"id": "uuid-ctx"}}
    monkeypatch.setenv("TIDESTRACKER_SERVICE_KEY", "key")
    monkeypatch.delenv("TIDESTRACKER_API_URL", raising=False)
    posted = []
    monkeypatch.setattr(tidestracker._requests, "post", lambda url, **kw: posted.append(url) or resp)
    _add(db, email="c@label.com", tracker_id=None)
    send = Sender()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send, heal=_heal(make_tracker=tce._create_tracker),
                               now=Clock(NEW + timedelta(hours=1)))
    c = _get(db)
    assert posted == ["https://risingtides-tracker.com/api/campaigns"]
    assert c.tracker_campaign_id == "uuid-ctx" and c.tracker_url == "https://risingtides-tracker.com/uuid-ctx"
    assert len(send.calls) == 1


def test_tracker_outside_the_app_without_a_key_says_so(monkeypatch):
    from campaign_manager.services import tidestracker

    monkeypatch.delenv("TIDESTRACKER_SERVICE_KEY", raising=False)
    try:
        tidestracker._config()
    except tidestracker.TidesTrackerError as exc:
        assert "TIDESTRACKER_SERVICE_KEY" in str(exc)
    else:
        raise AssertionError("expected TidesTrackerError")
