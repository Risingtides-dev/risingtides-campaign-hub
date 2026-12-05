"""Atomic outreach delivery admission: claim/dispatch/settle semantics with mocked provider."""
import pytest
import requests as req_module

from campaign_manager.models import Campaign, NetworkCreator, OutreachMessage

_MC_KEY = "mc-test-key-xxxxxxxxxxxxxxxxxxxxxxxx"
_SEND_URL_FMT = "/api/campaign/{slug}/outreach/send"


def _make_campaign(db, slug="admit"):
    with db.get_session() as s:
        c = Campaign(slug=slug, title="Admit", artist="Artist", song="Song")
        s.add(c)
        s.commit()
        return c.id


def _add_draft(db, campaign_id, username="alice", subscriber_id="sub-001"):
    with db.get_session() as s:
        s.add(NetworkCreator(username=username, manychat_subscriber_id=subscriber_id))
        s.commit()
    db.add_outreach_messages(campaign_id, [{"username": username, "rate": 50, "posts": 1}])


def _row(db, campaign_id, username="alice"):
    with db.get_session() as s:
        m = s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username
        ).one()
        return m.status, m.message_text, m.sent_at


def _set_status(db, campaign_id, status, username="alice"):
    with db.get_session() as s:
        s.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username
        ).update({"status": status})
        s.commit()


def _mock_post(monkeypatch, status_code=200, json_body=None, raise_exc=None):
    class FakeResponse:
        def __init__(self):
            self.status_code = status_code

        def json(self):
            if json_body is None:
                raise ValueError("no body")
            return json_body

    def fake_post(*args, **kwargs):
        if raise_exc:
            raise raise_exc
        return FakeResponse()

    monkeypatch.setattr(req_module, "post", fake_post)
    return fake_post


def test_claim_commits_text_before_provider_call(db, client, monkeypatch):
    """Row is in sending state with personalized text at the moment the provider POST fires."""
    cid = _make_campaign(db, "admit-commit")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY

    state_at_dispatch = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"status": "success"}

    def capture_post(url, headers=None, json=None, timeout=None):
        status, text, _ = _row(db, cid)
        state_at_dispatch["status"] = status
        state_at_dispatch["text"] = text
        return FakeResponse()

    monkeypatch.setattr(req_module, "post", capture_post)

    resp = client.post(_SEND_URL_FMT.format(slug="admit-commit"),
                       json={"message_template": "Hey {creator}, ${rate}"})
    assert resp.status_code == 200
    assert state_at_dispatch["status"] == "sending"
    assert state_at_dispatch["text"] == "Hey alice, $50.00"
    assert _row(db, cid)[0] == "sent"


def test_stale_draft_snapshot_loses_claim_without_provider_call(db, client, monkeypatch):
    """A concurrent claim moves the row to sending before our claim; we skip without a POST."""
    cid = _make_campaign(db, "admit-stale")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY

    # Pre-claim the row so our claim returns False
    db.claim_outreach_delivery(cid, "alice", "first claim")

    calls = []
    monkeypatch.setattr(req_module, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-stale"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == []
    assert resp.get_json()["errors"] == []
    assert calls == []
    assert _row(db, cid)[:2] == ("sending", "first claim")


def test_repeated_send_does_not_retry_sending_row(db, client, monkeypatch):
    """A row already in sending (from a previous hung attempt) is silently skipped."""
    cid = _make_campaign(db, "admit-repeat-sending")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY
    _set_status(db, cid, "sending")

    calls = []
    monkeypatch.setattr(req_module, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-repeat-sending"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == []
    assert calls == []
    assert _row(db, cid)[0] == "sending"


def test_repeated_send_does_not_retry_unknown_row(db, client, monkeypatch):
    """A row in unknown (previous unconfirmed outcome) is silently skipped."""
    cid = _make_campaign(db, "admit-repeat-unknown")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY
    _set_status(db, cid, "unknown")

    calls = []
    monkeypatch.setattr(req_module, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-repeat-unknown"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == []
    assert calls == []
    assert _row(db, cid)[0] == "unknown"


def test_connection_error_moves_to_unknown(db, client, monkeypatch):
    cid = _make_campaign(db, "admit-conn-err")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY
    _mock_post(monkeypatch, raise_exc=req_module.ConnectionError("refused"))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-conn-err"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["sent"] == []
    assert body["errors"][0]["username"] == "alice"
    assert body["errors"][0]["error"] == "Delivery outcome unknown; reconcile before retry"
    assert _row(db, cid)[0] == "unknown"


def test_non_200_response_moves_to_unknown_with_code(db, client, monkeypatch):
    cid = _make_campaign(db, "admit-non200")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY
    _mock_post(monkeypatch, status_code=503)

    resp = client.post(_SEND_URL_FMT.format(slug="admit-non200"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["sent"] == []
    assert body["errors"][0]["error"] == "ManyChat API error: 503"
    assert _row(db, cid)[0] == "unknown"


def test_non_success_200_body_moves_to_unknown(db, client, monkeypatch):
    cid = _make_campaign(db, "admit-non-success")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY
    _mock_post(monkeypatch, status_code=200, json_body={"status": "error", "message": "bad"})

    resp = client.post(_SEND_URL_FMT.format(slug="admit-non-success"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["sent"] == []
    assert body["errors"][0]["error"] == "Delivery outcome unknown; reconcile before retry"
    assert _row(db, cid)[0] == "unknown"


def test_malformed_json_200_moves_to_unknown(db, client, monkeypatch):
    cid = _make_campaign(db, "admit-malformed")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY

    class NonJsonResponse:
        status_code = 200

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(req_module, "post", lambda *a, **kw: NonJsonResponse())

    resp = client.post(_SEND_URL_FMT.format(slug="admit-malformed"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["errors"][0]["error"] == "Delivery outcome unknown; reconcile before retry"
    assert _row(db, cid)[0] == "unknown"


def test_worker_loss_leaves_sending_row_non_retryable(db, client, monkeypatch):
    """A sending row left by a crashed worker is NOT retried; it stays sending."""
    cid = _make_campaign(db, "admit-worker-loss")
    _add_draft(db, cid)
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY

    # Simulate previous worker: claimed the row but crashed before finishing
    db.claim_outreach_delivery(cid, "alice", "previous attempt text")
    assert _row(db, cid)[0] == "sending"

    calls = []
    monkeypatch.setattr(req_module, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-worker-loss"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == []
    assert calls == []
    # Row remains sending — requires manual reconciliation
    assert _row(db, cid)[0] == "sending"


def test_draft_without_subscriber_id_is_skipped(db, client, monkeypatch):
    """A draft whose network creator has no subscriber ID is not dispatched."""
    cid = _make_campaign(db, "admit-no-sub")
    with db.get_session() as s:
        s.add(NetworkCreator(username="bob", manychat_subscriber_id=""))
        s.commit()
    db.add_outreach_messages(cid, [{"username": "bob", "rate": 10, "posts": 1}])
    client.application.config["MANYCHAT_API_KEY"] = _MC_KEY

    calls = []
    monkeypatch.setattr(req_module, "post", lambda *a, **kw: calls.append((a, kw)))

    resp = client.post(_SEND_URL_FMT.format(slug="admit-no-sub"),
                       json={"message_template": "hi"})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == []
    assert calls == []
    assert db.get_outreach_message(cid, "bob")["status"] == "draft"
