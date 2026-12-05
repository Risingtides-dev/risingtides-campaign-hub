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
