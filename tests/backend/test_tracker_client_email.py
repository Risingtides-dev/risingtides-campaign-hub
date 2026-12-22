"""Client tracker-link email: one send per campaign, never a duplicate."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
import requests

from campaign_manager.models import Campaign
from campaign_manager.services import tracker_client_email as tce

SINCE = datetime(2026, 11, 25, 0, 0, 0)


def _cfg(**over):
    base = dict(
        since=SINCE, from_address="campaigns@example.test", from_name="Rising Tides",
        reply_to="", account_id="acct", api_token="tok", max_attempts=3,
    )
    base.update(over)
    return tce.EmailConfig(**base)


def _add(db, slug="c1", *, email="client@example.test", tracker_id="uuid-1",
         tracker_url="", created=SINCE + timedelta(hours=1), dashboard_sent=None):
    with db.get_session() as s:
        s.add(Campaign(
            slug=slug, title=f"T {slug}", artist="Artist", song="Song",
            client_email=email, tracker_campaign_id=tracker_id, tracker_url=tracker_url,
            created_at=created, dashboard_sent_at=dashboard_sent,
        ))
        s.commit()


def _get(db, slug="c1"):
    with db.get_session() as s:
        c = s.query(Campaign).filter_by(slug=slug).one()
        s.expunge(c)
        return c


class Clock:
    """A clock tests move by hand (the job's backoff reads it)."""

    def __init__(self, start=None):
        self.t = start or datetime.now()

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class Recorder:
    def __init__(self, behaviour=None):
        self.calls = []
        self.behaviour = behaviour

    def __call__(self, message, cfg):
        self.calls.append(message)
        if self.behaviour is not None:
            return self.behaviour(message)
        return {"delivered": [message["to"]], "permanent_bounces": [], "queued": []}


def test_sends_once_to_client_contact_with_tracker_link(db):
    _add(db)
    send = Recorder()
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 1
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 0
    assert len(send.calls) == 1
    msg = send.calls[0]
    assert msg["to"] == "client@example.test"
    assert "https://risingtides-tracker.com/uuid-1" in msg["text"]
    assert "Song by Artist" in msg["subject"]
    c = _get(db)
    assert c.tracker_email_sent_at is not None
    assert c.dashboard_sent_at is not None  # ticks the "Dashboard sent" box
    assert c.tracker_email_attempts == 1


def test_campaign_without_tracker_waits_then_sends_when_tracker_appears(db):
    _add(db, tracker_id=None)
    send = Recorder()
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 0
    with db.get_session() as s:  # e.g. written straight into the DB by other tooling
        s.query(Campaign).filter_by(slug="c1").update({"tracker_campaign_id": "uuid-9"})
        s.commit()
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 1
    assert "uuid-9" in send.calls[0]["text"]


def test_stale_tracker_url_is_canonicalised(db):
    _add(db, tracker_id=None, tracker_url="https://frontend-tidestracker.vercel.app/uuid-2")
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert "https://risingtides-tracker.com/uuid-2" in send.calls[0]["text"]


@pytest.mark.parametrize("kwargs", [
    {"email": ""},
    {"created": SINCE - timedelta(days=1)},           # existed before go-live: no backlog blast
    {"dashboard_sent": datetime(2026, 11, 25, 9)},    # team already handed it over
])
def test_not_eligible(db, kwargs):
    _add(db, **kwargs)
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert send.calls == []
    assert _get(db).tracker_email_sent_at is None


def test_invalid_address_is_skipped_and_noted(db):
    _add(db, email="not an email")
    send = Recorder()
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["skipped"] == 1
    assert send.calls == []
    assert _get(db).tracker_email_error


def test_definite_failure_releases_claim_and_retries_up_to_limit(db):
    _add(db)

    def fail(_m):
        raise tce.SendFailed("HTTP 500: boom")

    send = Recorder(fail)
    clock = Clock()
    for _ in range(5):
        tce.run_tracker_email_pass(cfg=_cfg(max_attempts=3), send=send, now=clock)
        clock.advance(hours=3)  # past every backoff wait
    assert len(send.calls) == 3
    c = _get(db)
    assert c.tracker_email_sent_at is None
    assert c.tracker_email_attempts == 3
    assert "boom" in c.tracker_email_error
    assert c.tracker_email_error.startswith("gave up after 3 tries")


def test_failure_then_success_sends_exactly_once(db):
    _add(db)
    outcomes = iter([tce.SendFailed("HTTP 503"), None])

    def flaky(m):
        exc = next(outcomes)
        if exc:
            raise exc
        return {"delivered": [m["to"]]}

    send = Recorder(flaky)
    clock = Clock()
    for _ in range(4):
        tce.run_tracker_email_pass(cfg=_cfg(), send=send, now=clock)
        clock.advance(hours=1)
    assert len(send.calls) == 2
    c = _get(db)
    assert c.tracker_email_sent_at is not None
    assert c.tracker_email_error is None


def test_uncertain_outcome_is_never_retried(db):
    _add(db)

    def unknown(_m):
        raise tce.SendUncertain("read timeout")

    send = Recorder(unknown)
    for _ in range(3):
        tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert len(send.calls) == 1
    c = _get(db)
    assert c.tracker_email_sent_at is not None
    assert "uncertain" in c.tracker_email_error


def test_bounce_is_recorded_without_ticking_dashboard_sent(db):
    _add(db)
    send = Recorder(lambda m: {"delivered": [], "permanent_bounces": [m["to"]]})
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert len(send.calls) == 1
    c = _get(db)
    assert c.tracker_email_sent_at is not None
    assert c.dashboard_sent_at is None
    assert "bounced" in c.tracker_email_error


def test_claim_blocks_a_concurrent_second_sender(db):
    _add(db)
    with db.get_session() as s:
        assert tce._claim(s, _get(db).id, datetime.now()) is True
    with db.get_session() as s:
        assert tce._claim(s, _get(db).id, datetime.now()) is False


def test_disabled_flag_sends_nothing(db, monkeypatch):
    _add(db)
    monkeypatch.delenv("TRACKER_EMAIL_ENABLED", raising=False)
    sent = []
    monkeypatch.setattr(tce, "cloudflare_send", lambda m, c: sent.append(m))
    assert tce.run_tracker_email_pass()["sent"] == 0
    assert sent == []


def test_enabled_but_unconfigured_sends_nothing(db, monkeypatch):
    _add(db)
    monkeypatch.setenv("TRACKER_EMAIL_ENABLED", "true")
    for name in ("TRACKER_EMAIL_SINCE", "TRACKER_EMAIL_FROM",
                 "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_EMAIL_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    sent = []
    monkeypatch.setattr(tce, "cloudflare_send", lambda m, c: sent.append(m))
    assert tce.run_tracker_email_pass()["sent"] == 0
    assert sent == []


def test_load_config_reads_env(monkeypatch):
    monkeypatch.setenv("TRACKER_EMAIL_SINCE", "2026-11-25T00:00:00")
    monkeypatch.setenv("TRACKER_EMAIL_FROM", "campaigns@example.test")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_EMAIL_API_TOKEN", "tok")
    monkeypatch.setenv("TRACKER_EMAIL_REPLY_TO", "team@example.test")
    cfg = tce.load_config()
    assert cfg.since == SINCE and cfg.reply_to == "team@example.test"
    monkeypatch.setenv("TRACKER_EMAIL_SINCE", "yesterday")
    assert tce.load_config() is None


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body


def test_cloudflare_send_request_shape_and_errors(monkeypatch):
    seen = {}

    def fake_post(url, json, timeout, headers):
        seen.update(url=url, json=json, headers=headers)
        return _Resp(200, {"success": True, "result": {"delivered": [json["to"]]}})

    monkeypatch.setattr(tce.requests, "post", fake_post)
    msg = {"to": "a@example.test", "from": {"address": "f@example.test", "name": "RT"},
           "subject": "s", "text": "t", "html": "<p>t</p>"}
    assert tce.cloudflare_send(msg, _cfg()) == {"delivered": ["a@example.test"]}
    assert seen["url"].endswith("/accounts/acct/email/sending/send")
    assert seen["headers"]["Authorization"] == "Bearer tok"

    monkeypatch.setattr(tce.requests, "post", lambda *a, **k: _Resp(
        403, {"success": False, "errors": [{"code": 10000, "message": "forbidden"}]}))
    with pytest.raises(tce.SendFailed, match="forbidden"):
        tce.cloudflare_send(msg, _cfg())

    def read_timeout(*a, **k):
        raise requests.ReadTimeout("slow")

    monkeypatch.setattr(tce.requests, "post", read_timeout)
    with pytest.raises(tce.SendUncertain):
        tce.cloudflare_send(msg, _cfg())

    from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

    def refused(*a, **k):
        reason = NewConnectionError(None, "Failed to establish a new connection: refused")
        raise requests.ConnectionError(MaxRetryError(None, "/send", reason))

    monkeypatch.setattr(tce.requests, "post", refused)
    with pytest.raises(tce.SendFailed):
        tce.cloudflare_send(msg, _cfg())

    def dropped(*a, **k):
        raise requests.ConnectionError(ProtocolError("Connection aborted.", ConnectionResetError()))

    monkeypatch.setattr(tce.requests, "post", dropped)
    with pytest.raises(tce.SendUncertain):
        tce.cloudflare_send(msg, _cfg())

    def bare(*a, **k):
        raise requests.ConnectionError("connection closed")

    monkeypatch.setattr(tce.requests, "post", bare)
    with pytest.raises(tce.SendUncertain):
        tce.cloudflare_send(msg, _cfg())

    class _BadJson(_Resp):
        def json(self):
            raise ValueError("Expecting value")

    for resp, expected in [
        (_BadJson(200, "{\"succ"), tce.SendUncertain),
        (_Resp(200, {"result": {}}), tce.SendUncertain),
        (_Resp(200, {"success": False, "errors": [{"message": "bad from"}]}), tce.SendFailed),
        (_Resp(502, {"success": False, "errors": [{"message": "bad gateway"}]}), tce.SendUncertain),
        (_BadJson(503, "Service Unavailable"), tce.SendUncertain),
        (_Resp(408, {"success": False}), tce.SendUncertain),
        (_Resp(429, {"success": False, "errors": [{"message": "rate limited"}]}), tce.SendFailed),
        (_BadJson(400, "bad request"), tce.SendFailed),
    ]:
        monkeypatch.setattr(tce.requests, "post", lambda *a, _r=resp, **k: _r)
        with pytest.raises(expected):
            tce.cloudflare_send(msg, _cfg())

    def tls_error(*a, **k):
        raise requests.exceptions.SSLError("bad record mac")

    monkeypatch.setattr(tce.requests, "post", tls_error)
    with pytest.raises(tce.SendUncertain):
        tce.cloudflare_send(msg, _cfg())

    def truncated(*a, **k):
        raise requests.exceptions.ChunkedEncodingError("Response ended prematurely")

    monkeypatch.setattr(tce.requests, "post", truncated)
    with pytest.raises(tce.SendUncertain):
        tce.cloudflare_send(msg, _cfg())


def test_unexpected_error_keeps_claim_and_never_resends(db):
    _add(db)

    def boom(message):
        raise RuntimeError("something odd after the request went out")

    send = Recorder(boom)
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["uncertain"] == 1
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 0
    assert len(send.calls) == 1
    assert _get(db).tracker_email_sent_at is not None


def test_reply_to_uses_rest_field_name(db):
    _add(db)
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(reply_to="team@example.test"), send=send)
    msg = send.calls[0]
    assert msg["reply_to"] == "team@example.test"
    assert "replyTo" not in msg


def test_button_href_equals_tracker_link(db):
    _add(db)
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    msg = send.calls[0]
    expected_url = "https://risingtides-tracker.com/uuid-1"
    assert f'href="{expected_url}"' in msg["html"]
    assert msg["html"].count(f'href="{expected_url}"') >= 2  # button + fallback


def test_reply_line_present_with_reply_to(db):
    _add(db)
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(reply_to="team@example.test"), send=send)
    msg = send.calls[0]
    assert "&middot; Questions? Just reply to this email." in msg["html"]
    assert "Questions? Just reply to this email." in msg["text"]


def test_reply_line_absent_without_reply_to(db):
    _add(db)
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(reply_to=""), send=send)
    msg = send.calls[0]
    assert "Questions?" not in msg["html"]
    assert "Questions?" not in msg["text"]


def test_braces_in_campaign_title_do_not_break_substitution(db):
    _add(db)
    with db.get_session() as s:
        s.query(Campaign).filter_by(slug="c1").update({"song": "Track {Remix}", "artist": ""})
        s.commit()
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    msg = send.calls[0]
    assert "Track {Remix}" in msg["text"]
    assert "Track {Remix}" in msg["subject"]
    assert "Track {Remix}" in msg["html"]


def test_dropped_connection_keeps_claim_and_never_resends(db):
    _add(db)

    def dropped(message):
        raise tce.SendUncertain("connection lost")

    send = Recorder(dropped)
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["uncertain"] == 1
    assert tce.run_tracker_email_pass(cfg=_cfg(), send=send)["sent"] == 0
    assert len(send.calls) == 1
    assert _get(db).tracker_email_sent_at is not None


def test_tracker_linked_from_trackers_page_is_emailed(db):
    from campaign_manager.models import TrackerCampaignLink
    from campaign_manager.services.tidestracker import tracker_url_for
    _add(db, tracker_id=None, tracker_url="")
    _add(db, "c2", tracker_id=None, tracker_url="")
    with db.get_session() as s:
        s.add(TrackerCampaignLink(tracker_id="overlay-uuid", campaign_slug="c1"))
        s.commit()
    send = Recorder()
    summary = tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert summary["sent"] == 1
    assert [m["to"] for m in send.calls] == ["client@example.test"]
    assert tracker_url_for("overlay-uuid") in send.calls[0]["text"]
    assert _get(db, "c2").tracker_email_sent_at is None


def test_html_escapes_campaign_text(db):
    _add(db)
    with db.get_session() as s:
        s.query(Campaign).filter_by(slug="c1").update({"song": "<b>x</b>"})
        s.commit()
    send = Recorder()
    tce.run_tracker_email_pass(cfg=_cfg(), send=send)
    assert "<b>x</b>" not in send.calls[0]["html"]
    assert "&lt;b&gt;x&lt;/b&gt;" in send.calls[0]["html"]


def _build(cfg=None, *, song="Song", artist="Artist", url="https://risingtides-tracker.com/uuid-1"):
    c = Campaign(slug="b1", title="T", artist=artist, song=song, client_email=" client@example.test ")
    return tce.build_message(c, url, cfg or _cfg())


def test_build_message_envelope_unchanged():
    msg = _build(_cfg(reply_to="team@example.test"))
    assert msg["to"] == "client@example.test"
    assert msg["from"] == {"address": "campaigns@example.test", "name": "Rising Tides"}
    assert msg["subject"] == "Your live tracker for Song by Artist"
    assert msg["reply_to"] == "team@example.test"
    assert "reply_to" not in _build()


def test_html_button_href_is_tracker_link_with_fallback_text():
    url = "https://risingtides-tracker.com/uuid-1?a=1&b=2"
    msg = _build(url=url)
    e_url = "https://risingtides-tracker.com/uuid-1?a=1&amp;b=2"
    body = msg["html"]
    assert f'<a href="{e_url}" target="_blank" style="display:inline-block;' in body
    assert f">{e_url}</a>" in body
    assert body.count(f'href="{e_url}"') == 2
    assert "Song by Artist</td>" in body
    assert "<title>Your live tracker for Song by Artist</title>" in body
    # Sent when the campaign is made, before any post exists: never claim it is live.
    assert ">YOUR TRACKER IS READY</td>" in body
    for part in (body, msg["text"]):
        assert "campaign is live" not in part.lower() and "going up now" not in part.lower()
    assert ">Rising Tides</td>" in body
    assert "{{" not in body and "<style" not in body and "<img" not in body
    assert msg["text"] == (
        "Your tracker is ready: Song by Artist\n\n"
        "Every video will show up on your tracker as it posts, with its views. "
        "It updates on its own, so you can check back any time.\n\n"
        "Open your tracker:\n"
        f"{url}\n\n"
        "Rising Tides\n"
    )


def test_reply_line_only_when_reply_to_configured():
    without = _build()
    assert "reply to this email" not in without["html"]
    assert "reply to this email" not in without["text"]
    with_reply = _build(_cfg(reply_to="team@example.test"))
    assert "Rising Tides &middot; Questions? Just reply to this email.</td>" in with_reply["html"]
    assert with_reply["text"].endswith("Rising Tides\n\nQuestions? Just reply to this email.\n")


def test_braces_and_specials_in_campaign_text_render_literally():
    msg = _build(song='{{URL}} {x} & "<i>"', artist="{0}", url='https://t.example/{{LABEL}}?q="a"&b')
    body = msg["html"]
    label = "{{URL}} {x} &amp; &quot;&lt;i&gt;&quot; by {0}"
    assert f"{label}</td>" in body
    assert "<i>" not in body
    assert body.count('href="https://t.example/{{LABEL}}?q=&quot;a&quot;&amp;b"') == 2
    assert msg["text"].startswith('Your tracker is ready: {{URL}} {x} & "<i>" by {0}\n')
    assert msg["subject"] == 'Your live tracker for {{URL}} {x} & "<i>" by {0}'


_CONTACT = "jake@risingtidesent.com"
_LINK = f'<a href="mailto:{_CONTACT}" style="color:#909098;text-decoration:underline;">{_CONTACT}</a>'


def test_contact_with_name_replaces_reply_line():
    for reply_to in ("", "team@example.test"):
        msg = _build(_cfg(reply_to=reply_to, contact_email=_CONTACT, contact_name="Jake"))
        assert (
            "Rising Tides &middot; This inbox isn't monitored. Questions? Email Jake at "
            f"{_LINK}</td>" in msg["html"]
        )
        assert msg["text"].endswith(
            "Rising Tides\n\nThis inbox isn't monitored. Questions? Email Jake at "
            f"{_CONTACT}\n"
        )
        assert "Just reply to this email" not in msg["html"]
        assert "Just reply to this email" not in msg["text"]
        assert ("reply_to" in msg) == bool(reply_to)


def test_contact_without_name_omits_name_cleanly():
    msg = _build(_cfg(contact_email=_CONTACT))
    assert f"Questions? Email {_LINK}</td>" in msg["html"]
    assert msg["text"].endswith(f"Questions? Email {_CONTACT}\n")
    assert " at " not in msg["text"].split("Rising Tides")[-1]


def test_no_contact_output_unchanged():
    assert _build(_cfg(contact_name="Jake")) == _build()
    with_reply = _build(_cfg(reply_to="team@example.test"))
    assert "Rising Tides &middot; Questions? Just reply to this email.</td>" in with_reply["html"]
    assert with_reply["text"].endswith("Rising Tides\n\nQuestions? Just reply to this email.\n")
    assert "monitored" not in with_reply["html"] + with_reply["text"]


def test_contact_replaces_reply_line_never_both_and_keeps_reply_to_header(db):
    _add(db)
    send = Recorder()
    cfg = _cfg(reply_to="team@example.test", contact_email=_CONTACT, contact_name="Jake")
    tce.run_tracker_email_pass(cfg=cfg, send=send)
    msg = send.calls[0]
    assert "Just reply to this email" not in msg["html"]
    assert "Just reply to this email" not in msg["text"]
    assert _CONTACT in msg["html"]
    assert msg["reply_to"] == "team@example.test"


def test_contact_name_and_address_are_escaped():
    msg = _build(_cfg(contact_email='a"b&c@example.test', contact_name="<Ja&ke> {x}"))
    assert "Email &lt;Ja&amp;ke&gt; {x} at " in msg["html"]
    assert 'href="mailto:a&quot;b&amp;c@example.test"' in msg["html"]
    assert "<Ja&ke>" not in msg["html"]
    assert "{{" not in msg["html"]
    assert "Email <Ja&ke> {x} at a\"b&c@example.test\n" in msg["text"]


def _env(monkeypatch):
    monkeypatch.setenv("TRACKER_EMAIL_SINCE", "2026-11-25T00:00:00")
    monkeypatch.setenv("TRACKER_EMAIL_FROM", "campaigns@example.test")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_EMAIL_API_TOKEN", "tok")
    monkeypatch.delenv("TRACKER_EMAIL_CONTACT_EMAIL", raising=False)
    monkeypatch.delenv("TRACKER_EMAIL_CONTACT_NAME", raising=False)


def test_load_config_reads_contact(monkeypatch):
    _env(monkeypatch)
    cfg = tce.load_config()
    assert cfg.contact_email == "" and cfg.contact_name == ""
    monkeypatch.setenv("TRACKER_EMAIL_CONTACT_EMAIL", f" {_CONTACT} ")
    monkeypatch.setenv("TRACKER_EMAIL_CONTACT_NAME", " Jake ")
    cfg = tce.load_config()
    assert cfg.contact_email == _CONTACT and cfg.contact_name == "Jake"


def test_invalid_contact_email_is_ignored_with_one_warning(monkeypatch, caplog):
    _env(monkeypatch)
    monkeypatch.setenv("TRACKER_EMAIL_CONTACT_EMAIL", "not an address")
    monkeypatch.setenv("TRACKER_EMAIL_CONTACT_NAME", "Jake")
    with caplog.at_level("WARNING", logger=tce.log.name):
        cfg = tce.load_config()
    assert cfg is not None and cfg.contact_email == ""
    assert sum("TRACKER_EMAIL_CONTACT_EMAIL" in r.getMessage() for r in caplog.records) == 1
    assert _build(cfg) == _build()


def test_invalid_contact_email_does_not_stop_sending(db, monkeypatch):
    _env(monkeypatch)
    monkeypatch.setenv("TRACKER_EMAIL_CONTACT_EMAIL", "bad@")
    _add(db)
    send = Recorder()
    assert tce.run_tracker_email_pass(cfg=tce.load_config(), send=send)["sent"] == 1
