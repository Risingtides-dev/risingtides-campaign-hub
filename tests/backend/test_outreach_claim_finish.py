"""Atomic outreach claim/finish helpers never return a row to draft."""
from campaign_manager.models import OutreachMessage

from tests.backend.test_outreach_send import _add_draft, _make_campaign


def _row(db, campaign_id, username="alice"):
    with db.get_session() as session:
        m = session.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username
        ).one()
        return m.status, m.message_text, m.sent_at


def _set_status(db, campaign_id, status, username="alice"):
    with db.get_session() as session:
        session.query(OutreachMessage).filter_by(
            campaign_id=campaign_id, username=username
        ).update({"status": status})
        session.commit()


def test_first_claim_wins_and_stores_text(db):
    cid = _make_campaign(db, "claim-first")
    _add_draft(db, cid)
    assert db.claim_outreach_delivery(cid, "Alice", "hello") is True
    assert _row(db, cid)[:2] == ("sending", "hello")
    assert db.claim_outreach_delivery(cid, "alice", "other") is False
    assert _row(db, cid)[:2] == ("sending", "hello")


def test_claim_missing_row_returns_false(db):
    cid = _make_campaign(db, "claim-missing")
    assert db.claim_outreach_delivery(cid, "ghost", "hi") is False


def test_claim_on_sent_or_unknown_returns_false(db):
    cid = _make_campaign(db, "claim-settled")
    _add_draft(db, cid)
    for status in ("sent", "unknown"):
        _set_status(db, cid, status)
        assert db.claim_outreach_delivery(cid, "alice", "hi") is False
        assert _row(db, cid)[0] == status


def test_finish_confirmed_marks_sent_with_timestamp(db):
    cid = _make_campaign(db, "finish-sent")
    _add_draft(db, cid)
    db.claim_outreach_delivery(cid, "alice", "hi")
    assert db.finish_outreach_delivery(cid, "alice", True) is True
    status, text, sent_at = _row(db, cid)
    assert (status, text) == ("sent", "hi")
    assert sent_at is not None


def test_finish_unconfirmed_marks_unknown(db):
    cid = _make_campaign(db, "finish-unknown")
    _add_draft(db, cid)
    db.claim_outreach_delivery(cid, "alice", "hi")
    assert db.finish_outreach_delivery(cid, "alice", False) is True
    status, _, sent_at = _row(db, cid)
    assert status == "unknown"
    assert sent_at is None


def test_finish_on_non_sending_row_changes_nothing(db):
    cid = _make_campaign(db, "finish-noop")
    _add_draft(db, cid)
    for status in ("draft", "sent", "unknown"):
        _set_status(db, cid, status)
        before = _row(db, cid)
        assert db.finish_outreach_delivery(cid, "alice", True) is False
        assert db.finish_outreach_delivery(cid, "alice", False) is False
        assert _row(db, cid) == before



def test_first_claim_returns_true_and_stores_text(db):
    campaign_id = _make_campaign(db, slug="claim-1")
    _add_draft(db, campaign_id)

    result = db.claim_outreach_delivery(campaign_id, "alice", "Hey alice!")
    assert result is True

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "sending"
    assert msg["message_text"] == "Hey alice!"


def test_second_claim_returns_false(db):
    campaign_id = _make_campaign(db, slug="claim-2")
    _add_draft(db, campaign_id)

    assert db.claim_outreach_delivery(campaign_id, "alice", "first") is True
    assert db.claim_outreach_delivery(campaign_id, "alice", "second") is False

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["message_text"] == "first"
    assert msg["status"] == "sending"


def test_claim_on_sent_row_returns_false(db):
    campaign_id = _make_campaign(db, slug="claim-3")
    _add_draft(db, campaign_id)
    db.claim_outreach_delivery(campaign_id, "alice", "msg")
    db.finish_outreach_delivery(campaign_id, "alice", confirmed=True)

    assert db.claim_outreach_delivery(campaign_id, "alice", "retry") is False
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "sent"


def test_claim_on_unknown_row_returns_false(db):
    campaign_id = _make_campaign(db, slug="claim-4")
    _add_draft(db, campaign_id)
    db.claim_outreach_delivery(campaign_id, "alice", "msg")
    db.finish_outreach_delivery(campaign_id, "alice", confirmed=False)

    assert db.claim_outreach_delivery(campaign_id, "alice", "retry") is False
    assert db.get_outreach_message(campaign_id, "alice")["status"] == "unknown"


def test_finish_confirmed_gives_sent_with_sent_at(db):
    campaign_id = _make_campaign(db, slug="finish-1")
    _add_draft(db, campaign_id)
    db.claim_outreach_delivery(campaign_id, "alice", "msg")

    db.finish_outreach_delivery(campaign_id, "alice", confirmed=True)

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "sent"
    assert msg["sent_at"] != ""


def test_finish_not_confirmed_gives_unknown(db):
    campaign_id = _make_campaign(db, slug="finish-2")
    _add_draft(db, campaign_id)
    db.claim_outreach_delivery(campaign_id, "alice", "msg")

    db.finish_outreach_delivery(campaign_id, "alice", confirmed=False)

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "unknown"
    assert msg["sent_at"] == ""


def test_finish_on_non_sending_row_is_noop(db):
    campaign_id = _make_campaign(db, slug="finish-3")
    _add_draft(db, campaign_id)

    # Row is still in 'draft'; finish should not touch it
    db.finish_outreach_delivery(campaign_id, "alice", confirmed=True)

    msg = db.get_outreach_message(campaign_id, "alice")
    assert msg["status"] == "draft"
    assert msg["sent_at"] == ""
