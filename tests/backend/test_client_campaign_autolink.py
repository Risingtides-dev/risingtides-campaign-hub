import json

import pytest

from campaign_manager.client_api import create_client_api
from campaign_manager.models import ClientCampaignSubmission
from campaign_manager.services import client_campaign_autolink as autolink

RULES = {"partner": {
    "email_domains": ["partner.example"],
    "partner_contains": ["partner media"],
    "notes_contains": ["bill to: partner media"],
}}
HEADERS = {"Authorization": "Bearer pilot-secret"}


def entry(**overrides):
    return {
        "page_id": "page-1", "artist": "Night Owls", "song": "First Light & Second Wind",
        "email": "ops@partner.example", "partner": "", "notes": "",
        "start": "2026-11-10", "created": "2026-11-09T12:00:00.000Z", **overrides,
    }


def campaign(**overrides):
    return {
        "id": 1, "slug": "night-owls-first-light", "artist": "Night Owls", "song": "First Light",
        "sound_url": "", "start_date": "2026-11-12", "created_at": "", "notion_page_id": None,
        **overrides,
    }


@pytest.fixture
def rules(monkeypatch):
    monkeypatch.setenv("CLIENT_CAMPAIGN_AUTOLINK", json.dumps(RULES))


def test_rules_ignore_malformed_and_match_everything_values(monkeypatch):
    monkeypatch.delenv("CLIENT_CAMPAIGN_AUTOLINK", raising=False)
    assert autolink.load_rules() == {}
    monkeypatch.setenv("CLIENT_CAMPAIGN_AUTOLINK", "{not json")
    assert autolink.load_rules() == {}
    monkeypatch.setenv("CLIENT_CAMPAIGN_AUTOLINK", json.dumps({
        "empty": {"email_domains": ["", "a"], "notes_contains": []},
        "partner": {"email_domains": ["Partner.Example "]},
        "": {"email_domains": ["x.example"]},
        "wrong": ["partner.example"],
    }))
    assert autolink.load_rules() == {"partner": {
        "email_domains": ["partner.example"], "partner_contains": [], "notes_contains": [],
    }}


def test_entry_client_uses_any_signal_and_refuses_ambiguity(rules):
    loaded = autolink.load_rules()
    assert autolink.entry_client(entry(), loaded) == "partner"
    assert autolink.entry_client(entry(email="x@other.example", partner="Partner Media"), loaded) == "partner"
    assert autolink.entry_client(
        entry(email="", notes="Invoice 2,500. Bill to: Partner Media. Start soon."), loaded
    ) == "partner"
    assert autolink.entry_client(entry(email="ops@notpartner.example"), loaded) is None
    assert autolink.entry_client(entry(email="x@other.example"), loaded) is None
    both = {**loaded, "rival": {"partner_contains": ["rival"]}}
    assert autolink.entry_client(entry(partner="Rival Records"), both) is None


def test_same_release_needs_artist_window_and_song():
    assert autolink.same_release(entry(), campaign())
    assert autolink.same_release(entry(), campaign(song="Second Wind"))
    assert not autolink.same_release(entry(), campaign(artist="Night Owl"))
    assert not autolink.same_release(entry(), campaign(song="Unrelated Single"))
    assert not autolink.same_release(entry(), campaign(start_date="2026-08-01"))
    assert not autolink.same_release(entry(), campaign(start_date="2027-02-01"))
    assert not autolink.same_release(entry(), campaign(start_date="", created_at=""))
    assert autolink.same_release(entry(song="Do not have yet"), campaign(song="Anything"))
    assert autolink.same_release(entry(start=""), campaign(start_date="2026-11-09"))
    assert autolink.same_release(
        entry(artist="Someone Else", page_id="abc-123"), campaign(notion_page_id="abc123", start_date="")
    )


def test_job_links_only_the_partners_campaigns_once(rules, monkeypatch, app, db):
    db.save_campaign("night-owls-first-light", {
        "title": "Night Owls - First Light", "artist": "Night Owls", "song": "First Light",
        "start_date": "2026-11-12",
    })
    db.save_campaign("night-owls-second-wind", {
        "title": "Night Owls - Second Wind", "artist": "Night Owls", "song": "Second Wind",
        "start_date": "2026-11-12",
    })
    db.save_campaign("night-owls-old", {
        "title": "Night Owls - First Light", "artist": "Night Owls", "song": "First Light",
        "start_date": "2026-03-01",
    })
    db.save_campaign("other-artist", {
        "title": "Other - Song", "artist": "Other Artist", "song": "Song", "start_date": "2026-11-12",
    })
    crm = [
        entry(),
        entry(page_id="page-2", artist="Other Artist", song="Song", email="a@label.example"),
        entry(page_id="page-3", artist="No Campaign Yet", song="N/A"),
    ]
    monkeypatch.setattr(autolink, "fetch_crm_entries", lambda: crm)

    planned = autolink.autolink_client_campaigns(dry_run=True)
    assert sorted(row["campaign"] for row in planned["linked"]) == [
        "night-owls-first-light", "night-owls-second-wind",
    ]
    with db.get_session() as session:
        assert session.query(ClientCampaignSubmission).count() == 0

    runner = app.test_cli_runner()
    result = runner.invoke(args=["client-campaigns", "autolink"])
    assert result.exit_code == 0, result.output
    first = json.loads(result.output)
    assert first["crm_entries"] == 2
    assert {row["client_id"] for row in first["linked"]} == {"partner"}
    assert len(first["linked"]) == 2
    assert autolink.autolink_client_campaigns()["linked"] == []

    client = create_client_api({
        "TESTING": True, "DATABASE_URL": "",
        "CLIENT_CAMPAIGN_ID": "partner", "CLIENT_CAMPAIGN_API_KEY": "pilot-secret",
    }).test_client()
    listed = client.get("/api/v1/campaigns", headers=HEADERS).json["campaigns"]
    assert sorted(row["song"] for row in listed) == ["First Light", "Second Wind"]
    assert all(row["status"] == "approved" and row["tracking"] for row in listed)


def test_job_reports_why_it_did_nothing(rules, monkeypatch, db):
    monkeypatch.setattr(autolink, "fetch_crm_entries", lambda: None)
    assert autolink.autolink_client_campaigns()["status"] == "crm_unavailable"
    monkeypatch.setattr(autolink, "fetch_crm_entries", lambda: [])
    assert autolink.autolink_client_campaigns() == {
        "status": "ok", "linked": [], "dry_run": False, "crm_entries": 0,
    }
    monkeypatch.delenv("CLIENT_CAMPAIGN_AUTOLINK")
    assert autolink.autolink_client_campaigns()["status"] == "no_rules"
    autolink.run_autolink_job()
