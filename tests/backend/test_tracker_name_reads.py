import pytest

from campaign_manager.blueprints import trackers


TRACKER_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
REVISION = "display_name_override_revision"


@pytest.mark.parametrize(
    "upstream, expected",
    [
        pytest.param({REVISION: 1, "display_name": "Renamed"}, "Renamed", id="rename"),
        pytest.param(
            {REVISION: 2, "display_name_override": None, "display_name": "Canonical"},
            "Canonical",
            id="clear",
        ),
        pytest.param({REVISION: 0, "display_name": "Canonical"}, "Hub label", id="revision-zero"),
        pytest.param({}, "Hub label", id="older-payload"),
        pytest.param(
            {"display_name_override": "Override", "display_name": "Effective"},
            "Effective",
            id="older-effective-name",
        ),
        pytest.param({"display_name_override": "Override"}, "Override", id="older-override"),
        pytest.param({REVISION: True, "display_name": "Canonical"}, "Hub label", id="boolean"),
    ],
)
def test_tracker_list_name(client, db, monkeypatch, upstream, expected):
    row = {"id": TRACKER_ID, "name": "Canonical", **upstream}
    monkeypatch.setattr(trackers, "list_tracker_campaigns", lambda: [row])
    db.set_tracker_name(TRACKER_ID, "Hub label")

    response = client.get("/api/trackers")

    assert response.status_code == 200
    (tracker,) = response.get_json()
    assert tracker["name"] == expected
    assert tracker["original_name"] == "Canonical"


@pytest.mark.parametrize(
    "upstream, expected",
    [
        ({"name": "Canonical", "display_name": "Renamed"}, "Renamed"),
        ({"name": "Canonical"}, "Canonical"),
        ({}, "Campaign title"),
    ],
)
def test_tracker_link_seeds_name(client, db, monkeypatch, upstream, expected):
    row = {"id": TRACKER_ID, **upstream}
    monkeypatch.setattr(trackers, "list_tracker_campaigns", lambda: [row])
    db.save_campaign("campaign", {"title": "Campaign title"})

    response = client.patch(f"/api/trackers/{TRACKER_ID}", json={"campaign_slug": "campaign"})

    assert response.status_code == 200
    assert db.get_tracker_names() == {TRACKER_ID: expected}
