"""A CRM sync that could not read or write something is a failed run."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from campaign_manager.blueprints import webhooks
from campaign_manager.services import notion, scheduler


def _entry(page="p1", title="Artist - Song", **extra):
    return {"notion_page_id": page, "title": title,
            "slug": title.lower().replace(" - ", "_").replace(" ", "_"),
            "artist": "Artist", "song": "Song", "official_sound": "", "sound_id": "", **extra}


def _fields(**extra):
    return {"content_types": None, "internal_captions": None, **extra}


def _sync(entries, fields=None):
    with patch.object(notion, "query_new_clients", return_value=entries), \
            patch.object(notion, "fetch_page_campaign_fields", return_value=fields or _fields()):
        return webhooks.sync_crm_campaigns()


# A bad row stops the sync, as before: a later row must not take what it claimed.

def test_the_sync_stops_at_the_first_row_that_raises(db):
    real = webhooks._intake_campaign

    def intake(entry):
        if entry["notion_page_id"] == "bad":
            raise ValueError("boom")
        return real(entry)

    with patch.object(webhooks, "_intake_campaign", side_effect=intake), pytest.raises(ValueError):
        _sync([_entry(page="bad", title="Bad - Row"), _entry()])
    assert db.get_campaign("artist_song") is None


# A linked page that cannot be read is a failed run, and its data is kept.

def test_a_failed_linked_page_read_is_not_ok(db):
    _sync([_entry(content_types=["Pop"]), _entry(page="p2", title="Next - Song")])
    with patch.object(notion, "query_new_clients", return_value=[]), \
            patch.object(notion, "fetch_page_campaign_fields",
                         side_effect=lambda page: None if page == "p1" else _fields(content_types=["Rock"])):
        result = webhooks.sync_crm_campaigns()
    assert not result["ok"]
    assert [e["slug"] for e in result["errors"]] == ["artist_song"]
    assert db.get_campaign("artist_song")["content_types"] == ["Pop"]
    assert db.get_campaign("next_song")["content_types"] == ["Rock"]


# Each run knows for itself whether the CRM was read.

def _unreadable(monkeypatch):
    monkeypatch.setenv("NOTION_API_KEY", "test-key")
    monkeypatch.setattr(notion, "resolve_data_source_id", lambda *a, **k: "")


def test_missing_credentials_are_a_failed_read(db, monkeypatch):
    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    result = webhooks.sync_crm_campaigns()
    assert result["crm_unreadable"] and not result["ok"]


def test_another_runs_good_read_does_not_hide_this_runs_failure(db, monkeypatch):
    _sync([_entry()])
    _unreadable(monkeypatch)

    def meanwhile(page):  # a second sync reads the CRM fine while this one runs
        with patch.object(notion, "resolve_data_source_id", return_value="ds"), \
                patch.object(notion, "_query_all_client_pages", return_value=[]):
            notion.query_new_clients(set())

    with patch.object(notion, "fetch_page_campaign_fields", side_effect=meanwhile):
        result = webhooks.sync_crm_campaigns()
    assert result["crm_unreadable"] and not result["ok"]


# The scheduled run reports a failure whenever the sync is not ok.

def _logged_as_failed(caplog):
    failed = any(r.levelname == "ERROR" and "notion_crm_sync failed" in r.message
                 for r in caplog.records)
    return failed and "notion_crm_sync done" not in caplog.text


@pytest.mark.parametrize("has_key", [True, False])
def test_the_scheduled_run_reports_an_unreadable_crm_as_failed(db, monkeypatch, caplog, has_key):
    _unreadable(monkeypatch)
    if not has_key:
        monkeypatch.delenv("NOTION_API_KEY")
    with caplog.at_level("INFO"):
        scheduler.run_notion_crm_sync()
    assert _logged_as_failed(caplog)


@pytest.mark.parametrize("fields", [None, "raise"])
def test_the_scheduled_run_reports_a_failed_row_or_page_read_as_failed(db, monkeypatch, caplog, fields):
    _sync([_entry()])
    monkeypatch.setenv("NOTION_API_KEY", "test-key")
    read = {"return_value": None} if fields is None else {"side_effect": RuntimeError("bad row")}
    with patch.object(notion, "query_new_clients", return_value=[]), \
            patch.object(notion, "fetch_page_campaign_fields", **read), caplog.at_level("INFO"):
        scheduler.run_notion_crm_sync()
    assert _logged_as_failed(caplog)
