"""Tests for repeat-booking intake (F-HUB-REPEAT-BOOKING-DROPPED-1028).

A CRM booking whose title slugs to an existing campaign is a repeat booking,
not a duplicate: it must become its own round-suffixed campaign keyed by
notion_page_id. Both intake paths (/webhooks/notion and /webhooks/notion/sync)
share one implementation, so these tests run each scenario against both.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest


pytestmark = pytest.mark.integration


SOUND = "https://www.tiktok.com/music/shared-1234567890123456789"
_NOTION_SECRET = "test-notion-webhook-secret-0123456789abcdef"


def _entry(page_id, title="Big Moochie grape - Still signed to Dolph", *,
           artist="Big Moochie Grape", song="Still Signed to Dolph",
           budget=1250.0, round_value="", captions=None,
           content_types=None, sound=SOUND, start_date="2026-10-27"):
    """A normalized CRM entry with the same shape as query_new_clients rows."""
    return {
        "notion_page_id": page_id,
        "title": title,
        "slug": "big_moochie_grape_still_signed_to_dolph",
        "artist": artist,
        "song": song,
        "official_sound": sound,
        "sound_id": "1234567890123456789",
        "insta_sound": "",
        "cobrand_share_url": "",
        "start_date": start_date,
        "budget": budget,
        "campaign_stage": "",
        "round": round_value,
        "label": "",
        "project_lead": [],
        "client_email": "",
        "content_types": content_types or [],
        "internal_captions": captions,
        "platform_split": {},
    }


@pytest.fixture(autouse=True)
def _notion_webhook_secret(monkeypatch):
    monkeypatch.setenv("NOTION_WEBHOOK_SECRET", _NOTION_SECRET)


def _post_webhook(client, page_id, *, round_value="", budget=1250.0, artist=None, song=None, sound=SOUND,
                  start_date="2026-10-27"):
    return client.post("/api/webhooks/notion", headers={"X-Notion-Webhook-Secret": _NOTION_SECRET}, json={
        "artist": artist or "Big Moochie Grape",
        "song": song or "Still Signed to Dolph",
        "title": "Big Moochie grape - Still signed to Dolph",
        "budget": str(budget),
        "round": round_value,
        "notion_page_id": page_id,
        "tiktok_sound_link": sound,
        "start_date": start_date,
    })


def _post_sync(client, entries):
    with patch("campaign_manager.services.notion.query_new_clients", return_value=entries), patch(
        "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
    ):
        return client.post("/api/webhooks/notion/sync")


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t1_two_rounds_same_title_sound_become_two_campaigns(client, db, path):
    """T1: two CRM entries, same title + sound, second 'Round 2' -> two campaigns;
    second slug '<base>_round_2'; its budget is its own Media Spend."""
    first = _entry("page-r1", budget=1000.0)
    second = _entry("page-r2", budget=1250.0, round_value="Round 2")

    if path == "webhook":
        r1 = _post_webhook(client, "page-r1", budget=1000.0)
        assert r1.status_code == 201
        r2 = _post_webhook(client, "page-r2", budget=1250.0, round_value="Round 2")
        assert r2.status_code == 201, r2.get_json()
        assert r2.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph_round_2"
    else:
        resp = _post_sync(client, [first, second])
        assert resp.status_code == 200
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph",
            "big_moochie_grape_still_signed_to_dolph_round_2",
        }, body

    base = db.get_campaign("big_moochie_grape_still_signed_to_dolph")
    round2 = db.get_campaign("big_moochie_grape_still_signed_to_dolph_round_2")
    assert base is not None
    assert round2 is not None
    assert base["budget"] == 1000.0
    assert round2["budget"] == 1250.0
    assert round2["round"] == "Round 2"
    # Each round tracks its own CRM page.
    assert round2["notion_page_id"] == "page-r2"


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t2_same_page_id_is_idempotent(client, db, path):
    """T2: the SAME notion_page_id seen twice -> one campaign (no duplicate)."""
    entry = _entry("page-same", budget=1250.0)

    if path == "webhook":
        first = _post_webhook(client, "page-same", budget=1250.0)
        assert first.status_code == 201
        second = _post_webhook(client, "page-same", budget=1250.0)
        assert second.status_code == 200, second.get_json()
    else:
        resp = _post_sync(client, [entry, dict(entry)])
        assert resp.status_code == 200
        body = resp.get_json()
        assert len(body["created"]) == 1, body
        assert {s["slug"] for s in body["skipped"]} == {
            "big_moochie_grape_still_signed_to_dolph"
        }

    assert db.get_campaign("big_moochie_grape_still_signed_to_dolph") is not None
    assert "big_moochie_grape_still_signed_to_dolph_round_2" not in db.get_campaign_slugs()


def test_t2b_sync_recreates_no_duplicate_after_webhook(client, db):
    """T2 race: webhook already created the page; sync must skip, not duplicate."""
    assert _post_webhook(client, "page-race").status_code == 201
    entry = _entry("page-race")
    resp = _post_sync(client, [entry])
    body = resp.get_json()
    assert body["created"] == []
    assert {s["slug"] for s in body["skipped"]} == {
        "big_moochie_grape_still_signed_to_dolph"
    }
    assert len(db.get_campaign_slugs()) == 1


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t3_round_sibling_sound_allowed_but_different_song_refused(client, db, path):
    """T3: reused sound allowed only for a new round of the same artist+song;
    same sound on a DIFFERENT song is still 'duplicate sound URL'."""
    first = _entry("page-r1", budget=1000.0)

    # Different song, same sound -> refused.
    other_song = _entry(
        "page-other", title="Other - Different Song",
        artist="Other", song="Different Song", budget=500.0,
    )
    other_song["slug"] = "other_different_song"

    if path == "webhook":
        assert _post_webhook(client, "page-r1", budget=1000.0).status_code == 201
        dup = client.post("/api/webhooks/notion", headers={"X-Notion-Webhook-Secret": _NOTION_SECRET}, json={
            "artist": "Other", "song": "Different Song",
            "title": "Other - Different Song", "budget": "500",
            "notion_page_id": "page-other", "tiktok_sound_link": SOUND,
        })
        assert dup.status_code == 409
        assert dup.get_json()["code"] == "duplicate"
        # Same artist+song, new page, explicit round -> allowed.
        r2 = _post_webhook(client, "page-r2", budget=1250.0, round_value="Round 2")
        assert r2.status_code == 201, r2.get_json()
    else:
        resp = _post_sync(client, [first, other_song])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph"
        }
        assert {s["slug"] for s in body["skipped"]} == {"other_different_song"}
        assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"])
        # Same artist+song, new page, explicit round -> allowed on next sync.
        resp = _post_sync(client, [_entry("page-r2", budget=1250.0, round_value="Round 2")])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph_round_2"
        }

    assert db.campaign_exists("other_different_song") is False
    assert "big_moochie_grape_still_signed_to_dolph_round_2" in db.get_campaign_slugs()


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t4_no_round_gets_next_free_round_number(client, db, path):
    """T4: no Round set but a new page id with the same title -> next free
    '_round_N' slug (N = existing count + 1), never a 409."""
    first = _entry("page-r1", budget=1000.0)
    second = _entry("page-no-round", budget=1250.0)

    if path == "webhook":
        assert _post_webhook(client, "page-r1", budget=1000.0).status_code == 201
        resp = _post_webhook(client, "page-no-round", budget=1250.0)
        assert resp.status_code == 201, resp.get_json()
        assert resp.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph_round_2"
    else:
        resp = _post_sync(client, [first, second])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph",
            "big_moochie_grape_still_signed_to_dolph_round_2",
        }

    # A third round, still no explicit Round, gets the next free number.
    third = _entry("page-no-round-3", budget=750.0)
    if path == "webhook":
        resp = _post_webhook(client, "page-no-round-3", budget=750.0)
        assert resp.status_code == 201
        assert resp.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph_round_3"
    else:
        resp = _post_sync(client, [third])
        assert {c["slug"] for c in resp.get_json()["created"]} == {
            "big_moochie_grape_still_signed_to_dolph_round_3"
        }


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t4b_legacy_campaign_new_page_becomes_round_sibling(client, db, path):
    """MED: a legacy campaign (empty notion_page_id) + a new CRM page with the
    same title becomes a round sibling, never a silent content_types merge."""
    # Round 1 exists as a legacy campaign imported before page ids were
    # recorded: no notion_page_id, same title slug, same sound.
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph",
        "notion_page_id": "",
        "artist": "Big Moochie Grape",
        "song": "Still Signed to Dolph",
        "official_sound": SOUND,
        "sound_id": "1234567890123456789",
        "start_date": "2026-09-01",
        "budget": 1000.0,
        "content_types": ["Trucktok"],
    })

    if path == "webhook":
        resp = _post_webhook(client, "page-new", budget=1250.0, round_value="Round 2")
        assert resp.status_code == 201, resp.get_json()
        assert resp.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph_round_2"
    else:
        entry = _entry("page-new", budget=1250.0, round_value="Round 2",
                       content_types=["POV"])
        resp = _post_sync(client, [entry])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph_round_2"
        }, body

    legacy = db.get_campaign("big_moochie_grape_still_signed_to_dolph")
    assert legacy is not None
    assert legacy["content_types"] == ["Trucktok"]  # not clobbered by round 2's tags
    assert not legacy["notion_page_id"]  # still the legacy (unkeyed) row
    round2 = db.get_campaign("big_moochie_grape_still_signed_to_dolph_round_2")
    assert round2 is not None
    assert round2["budget"] == 1250.0
    assert round2["notion_page_id"] == "page-new"


def test_t5_existing_row_refresh_pass_unchanged(client, db):
    """T5: the existing-row refresh pass (content_types / internal_captions by
    notion_page_id) is unchanged for existing fixtures."""
    db.save_campaign("old_campaign", {
        "title": "Old", "notion_page_id": "page-old", "content_types": [],
    })
    with patch(
        "campaign_manager.services.notion.query_new_clients", return_value=[]
    ), patch(
        "campaign_manager.services.notion.fetch_page_campaign_fields",
        return_value={"content_types": ["Trucktok", "Coffee"], "internal_captions": None},
    ) as fetch:
        resp = client.post("/api/webhooks/notion/sync")
    body = resp.get_json()
    assert {"slug": "old_campaign", "content_types": ["Trucktok", "Coffee"]} in body["refreshed"]
    assert db.get_campaign("old_campaign")["content_types"] == ["Trucktok", "Coffee"]
    fetch.assert_called_once_with("page-old")


def test_t5b_unreadable_page_never_empties(client, db):
    db.save_campaign("unreadable", {
        "title": "U", "notion_page_id": "page-gone", "content_types": ["Trucktok"],
        "internal_captions": "kept line",
    })
    with patch(
        "campaign_manager.services.notion.query_new_clients", return_value=[]
    ), patch(
        "campaign_manager.services.notion.fetch_page_campaign_fields", return_value=None,
    ):
        resp = client.post("/api/webhooks/notion/sync")
    assert resp.get_json()["refreshed"] == []
    meta = db.get_campaign("unreadable")
    assert meta["content_types"] == ["Trucktok"]
    assert meta["internal_captions"] == "kept line"


def test_t7_operator_edited_fields_untouched(client, db):
    """T7: nothing on an existing campaign is stamped by a repeat-booking row."""
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph",
        "notion_page_id": "page-r1",
        "artist": "Big Moochie Grape",
        "song": "Still Signed to Dolph",
        "budget": 1000.0,
        "label": "Operator Edited Label",
        "internal_captions": "round one line",
        "content_types": [],
    })
    # New page, same title -> must become a separate round, leaving the
    # original row byte-identical on operator-edited fields.
    entry = _entry("page-r2", budget=1250.0, round_value="Round 2",
                   captions="round two line")
    resp = _post_sync(client, [entry])
    assert {c["slug"] for c in resp.get_json()["created"]} == {
        "big_moochie_grape_still_signed_to_dolph_round_2"
    }
    original = db.get_campaign("big_moochie_grape_still_signed_to_dolph")
    assert original["budget"] == 1000.0
    assert original["label"] == "Operator Edited Label"
    assert original["internal_captions"] == "round one line"
    assert original["notion_page_id"] == "page-r1"


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t6_sound_reuse_other_title_no_page_refused(client, db, path):
    """S1120-1: same artist+song+sound under a DIFFERENT title, no page id, is
    still a 'duplicate sound URL' (refused exactly like main), not a new round.

    A reused sound is allowed only for a repeat booking that takes the
    round-suffixed path (same base slug). A retyped title never gets that
    path, so the old one-sound-per-campaign guard must still bite.
    """
    first = _entry("page-r1", budget=1000.0)

    if path == "webhook":
        assert _post_webhook(client, "page-r1", budget=1000.0).status_code == 201
        dup = client.post("/api/webhooks/notion", headers={"X-Notion-Webhook-Secret": _NOTION_SECRET}, json={
            "artist": "Big Moochie Grape",
            "song": "Still Signed to Dolph",
            "title": "Big Moochie grape - Still signed to Dolph (typo)",
            "budget": "500",
            "notion_page_id": "",
            "tiktok_sound_link": SOUND,
        })
        assert dup.status_code == 409, dup.get_json()
        assert dup.get_json()["code"] == "duplicate"
    else:
        other = _entry("", title="Big Moochie grape - Still signed to Dolph (typo)",
                       budget=500.0)
        other["slug"] = "big_moochie_grape_still_signed_to_dolph_typo"
        resp = _post_sync(client, [first, other])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph"
        }, body
        assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"]), body

    # Only round 1 exists; the retyped-title row never becomes a campaign.
    assert db.campaign_exists("big_moochie_grape_still_signed_to_dolph")
    assert len(db.get_campaign_slugs()) == 1


@pytest.mark.parametrize("path", ["webhook", "sync"])
def test_t6b_sound_reuse_other_title_new_page_refused(client, db, path):
    """S1120-1: same artist+song+sound under a DIFFERENT title with a NEW page
    id (but not a round of the existing campaign) is refused like main."""
    first = _entry("page-r1", budget=1000.0)

    if path == "webhook":
        assert _post_webhook(client, "page-r1", budget=1000.0).status_code == 201
        dup = client.post("/api/webhooks/notion", headers={"X-Notion-Webhook-Secret": _NOTION_SECRET}, json={
            "artist": "Big Moochie Grape",
            "song": "Still Signed to Dolph",
            "title": "Big Moochie grape - Still signed to Dolph (typo)",
            "budget": "500",
            "notion_page_id": "page-other-title",
            "tiktok_sound_link": SOUND,
        })
        assert dup.status_code == 409, dup.get_json()
        assert dup.get_json()["code"] == "duplicate"
    else:
        other = _entry("page-other-title",
                       title="Big Moochie grape - Still signed to Dolph (typo)",
                       budget=500.0)
        other["slug"] = "big_moochie_grape_still_signed_to_dolph_typo"
        resp = _post_sync(client, [first, other])
        body = resp.get_json()
        assert {c["slug"] for c in body["created"]} == {
            "big_moochie_grape_still_signed_to_dolph"
        }, body
        assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"]), body

    assert db.campaign_exists("big_moochie_grape_still_signed_to_dolph")
    assert len(db.get_campaign_slugs()) == 1


@pytest.mark.parametrize("round_value", ["", "Round 2"])
def test_t4c_legacy_row_same_round_is_not_duplicated(client, db, round_value):
    """A legacy row (no page id) may be this very CRM page: without a later
    round than its own, the new page is refused, not copied every sync."""
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph", "notion_page_id": "",
        "round": "Round 2", "budget": 1000.0,
    })
    body = _post_sync(client, [_entry("page-new", round_value=round_value)]).get_json()
    assert body["created"] == []
    assert db.get_campaign_slugs() == ["big_moochie_grape_still_signed_to_dolph"]


def test_created_round_roster_is_not_replaced(client, db, monkeypatch):
    """Intake never rewrites the roster after the insert commits, so a booking
    added in between cannot be deleted."""
    writes = []
    monkeypatch.setattr(db, "save_creators", lambda *args, **kwargs: writes.append(args))
    resp = _post_sync(client, [_entry("page-r1"), _entry("page-r2", round_value="Round 2")])
    assert len(resp.get_json()["created"]) == 2
    assert writes == []


def test_round_sound_reuse_limited_to_same_title_family(client, db):
    """Same artist+song under another title keeps its sound: a repeat booking
    of one title cannot take a different title's sound."""
    other_sound = "https://www.tiktok.com/music/other-9876543210987654321"
    first = _entry("page-a1", sound=SOUND)
    other_title = _entry("page-b1", title="Still Signed to Dolph (Remix)", sound=other_sound)
    other_title["slug"] = "still_signed_to_dolph_remix"
    body = _post_sync(client, [first, other_title]).get_json()
    assert len(body["created"]) == 2, body

    taken = _post_sync(client, [_entry("page-a2", round_value="Round 2", sound=other_sound)]).get_json()
    assert taken["created"] == []
    assert any(s["reason"] == "duplicate sound URL" for s in taken["skipped"])
    assert not db.campaign_exists("big_moochie_grape_still_signed_to_dolph_round_2")

    own = _post_sync(client, [_entry("page-a2", round_value="Round 2", sound=SOUND)]).get_json()
    assert [c["slug"] for c in own["created"]] == ["big_moochie_grape_still_signed_to_dolph_round_2"]


def test_competing_insert_retries_round_allocation(client, db, monkeypatch):
    """When another booking claims the chosen round slug first, intake
    allocates the next free round instead of reporting a conflict."""
    assert len(_post_sync(client, [_entry("page-r1")]).get_json()["created"]) == 1
    real_save = db.save_campaign
    raced = []

    def racing_save(slug, meta, **kwargs):
        if not raced:
            raced.append(slug)
            assert real_save(slug, {**meta, "notion_page_id": "page-rival", "official_sound": ""}) is None
        return real_save(slug, meta, **kwargs)

    monkeypatch.setattr(db, "save_campaign", racing_save)
    body = _post_sync(client, [_entry("page-r2")]).get_json()
    assert raced == ["big_moochie_grape_still_signed_to_dolph_round_2"]
    assert [c["slug"] for c in body["created"]] == ["big_moochie_grape_still_signed_to_dolph_round_3"]
    assert db.get_campaign("big_moochie_grape_still_signed_to_dolph_round_3")["notion_page_id"] == "page-r2"


def test_long_base_slug_round_fits_column(client, db):
    """A base slug near 255 characters still yields a 255-character round slug,
    and later rounds recognise it as a sibling."""
    base = "a" * 252
    first = _entry("page-l1")
    first["slug"] = base
    assert [c["slug"] for c in _post_sync(client, [first]).get_json()["created"]] == [base]

    second = _entry("page-l2")
    second["slug"] = base
    slug2 = _post_sync(client, [second]).get_json()["created"][0]["slug"]
    assert len(slug2) <= 255 and slug2.endswith("_round_2")

    third = _entry("page-l3")
    third["slug"] = base
    slug3 = _post_sync(client, [third]).get_json()["created"][0]["slug"]
    assert len(slug3) <= 255 and slug3.endswith("_round_3")
    # Re-sync of the second page stays one campaign.
    assert _post_sync(client, [second]).get_json()["created"] == []


@pytest.mark.parametrize("incoming", ["Round 2", "Round 3"])
def test_legacy_later_round_cannot_gain_earlier_or_equal_sibling(client, db, incoming):
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph",
        "notion_page_id": "",
        "artist": "Big Moochie Grape",
        "song": "Still Signed to Dolph",
        "official_sound": SOUND,
        "round": "Round 3",
    })
    body = _post_sync(client, [_entry("page-new", round_value=incoming)]).get_json()
    assert body["created"] == []
    assert db.get_campaign_slugs() == ["big_moochie_grape_still_signed_to_dolph"]


@pytest.mark.parametrize("first_date,second_date", [("", "2026-10-27"), ("2026-10-01", ""), ("2026-10-01", "soon")])
def test_round_sound_reuse_requires_dates(client, db, first_date, second_date):
    """Sound reuse needs a dated boundary on both rounds; otherwise refused."""
    _post_sync(client, [_entry("page-r1", start_date=first_date)])
    body = _post_sync(client, [_entry("page-r2", round_value="Round 2", start_date=second_date)]).get_json()
    assert body["created"] == []
    assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"])


def test_round_sound_reuse_requires_matching_sound_id(client, db):
    """Without the shared sound ID the round boundary cannot apply."""
    first = _entry("page-r1")
    first["sound_id"] = ""
    _post_sync(client, [first])
    body = _post_sync(client, [_entry("page-r2", round_value="Round 2")]).get_json()
    assert body["created"] == []
    assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"])


def test_padded_page_id_is_stored_normalized_and_matched(client, db):
    """Lookup and storage use the same trimmed CRM page id."""
    resp = _post_webhook(client, "  page-r1  ")
    assert resp.status_code == 201
    assert db.get_campaign(resp.get_json()["slug"])["notion_page_id"] == "page-r1"
    body = _post_sync(client, [_entry("page-r1")]).get_json()
    assert body["created"] == []
    assert len(db.get_campaign_slugs()) == 1


def test_stored_padded_page_id_still_matches(client, db):
    """Rows saved before normalization with a padded id still match."""
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph", "notion_page_id": " page-r1 ",
        "official_sound": SOUND, "sound_id": "1234567890123456789", "start_date": "2026-10-27",
    })
    resp = _post_webhook(client, "page-r1")
    assert resp.status_code == 200
    assert resp.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph"
    assert len(db.get_campaign_slugs()) == 1


def test_concurrent_link_of_same_page_is_existing(client, db, monkeypatch):
    """A page linked by a competing intake after our lookup answers 200."""
    from campaign_manager import db as db_mod
    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph", "notion_page_id": "page-r1",
        "official_sound": SOUND, "sound_id": "1234567890123456789", "start_date": "2026-10-27",
    })
    real_lookup = db_mod.get_campaign_by_notion_page_id
    calls = {"n": 0}

    def stale_first_lookup(page_id):
        calls["n"] += 1
        return None if calls["n"] == 1 else real_lookup(page_id)

    monkeypatch.setattr(db_mod, "get_campaign_by_notion_page_id", stale_first_lookup)
    resp = _post_webhook(client, "page-r1")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["slug"] == "big_moochie_grape_still_signed_to_dolph"
    assert len(db.get_campaign_slugs()) == 1


_UUID_HYPHENATED = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
_UUID_COMPACT = "1A2B3C4D5E6F4A7B8C9D0E1F2A3B4C5D"


def test_page_id_uuid_formats_are_one_booking(client, db):
    """An unhyphenated webhook id and the hyphenated CRM id are one page."""
    resp = _post_webhook(client, _UUID_COMPACT)
    assert resp.status_code == 201
    slug = resp.get_json()["slug"]
    assert db.get_campaign(slug)["notion_page_id"] == _UUID_HYPHENATED
    body = _post_sync(client, [_entry(_UUID_HYPHENATED)]).get_json()
    assert body["created"] == []
    assert db.get_campaign_slugs() == [slug]


def test_stored_unhyphenated_page_id_still_matches(client, db):
    """A row stored before normalization with a compact UUID still matches."""
    from campaign_manager.models import Campaign

    db.save_campaign("big_moochie_grape_still_signed_to_dolph", {
        "title": "Big Moochie grape - Still signed to Dolph", "notion_page_id": _UUID_HYPHENATED,
        "official_sound": SOUND, "sound_id": "1234567890123456789", "start_date": "2026-10-27",
    })
    with db.get_session() as s:
        s.query(Campaign).update({Campaign.notion_page_id: _UUID_COMPACT.lower()})
        s.commit()
    assert db.get_campaign_by_notion_page_id(_UUID_HYPHENATED)["slug"] == "big_moochie_grape_still_signed_to_dolph"
    resp = _post_webhook(client, _UUID_HYPHENATED)
    assert resp.status_code == 200
    body = _post_sync(client, [_entry(_UUID_HYPHENATED.upper())]).get_json()
    assert body["created"] == []
    assert db.get_campaign_slugs() == ["big_moochie_grape_still_signed_to_dolph"]


def test_truncated_round_slugs_keep_family_identity(client, db):
    """Long bases that differ only past the cut get distinct round slugs, and
    one family's round cannot take the other family's sound."""
    base_a = "a" * 254 + "x"
    base_b = "a" * 254 + "y"
    assert db.round_slug(base_a, 2) != db.round_slug(base_b, 2)
    assert len(db.round_slug(base_a, 2)) <= 255
    assert db.is_round_of(db.round_slug(base_a, 2), base_a)
    assert not db.is_round_of(db.round_slug(base_a, 2), base_b)

    other_sound = "https://www.tiktok.com/music/other-9876543210987654321"
    first_a = _entry("page-a1")
    first_a["slug"] = base_a
    first_b = _entry("page-b1", title="Other title", sound=other_sound)
    first_b["slug"] = base_b
    assert len(_post_sync(client, [first_a, first_b]).get_json()["created"]) == 2
    second_a = _entry("page-a2", round_value="Round 2")
    second_a["slug"] = base_a
    assert _post_sync(client, [second_a]).get_json()["created"][0]["slug"] == db.round_slug(base_a, 2)

    taken = _entry("page-b2", title="Other title", round_value="Round 2")
    taken["slug"] = base_b
    body = _post_sync(client, [taken]).get_json()
    assert body["created"] == []
    assert any(s["reason"] == "duplicate sound URL" for s in body["skipped"])
