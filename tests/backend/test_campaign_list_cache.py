"""GET /api/campaigns response cache: same body, far fewer queries."""
from __future__ import annotations

import time

import pytest
from sqlalchemy import event

from campaign_manager.blueprints import campaigns as campaigns_bp_module

pytestmark = pytest.mark.integration


def _seed(client, n=6):
    for i in range(n):
        resp = client.post("/api/campaign/create", json={"title": f"Artist {i} - Song {i}", "budget": 100 + i})
        assert resp.status_code in (200, 201)


def _count_queries(engine):
    counter = {"n": 0}

    def _on_execute(*_args, **_kwargs):
        counter["n"] += 1

    event.listen(engine, "before_cursor_execute", _on_execute)
    return counter, lambda: event.remove(engine, "before_cursor_execute", _on_execute)


class TestCampaignListCache:
    def test_cached_body_equals_uncached_and_skips_queries(self, client, engine, monkeypatch):
        _seed(client)
        monkeypatch.setenv("CAMPAIGNS_LIST_CACHE_TTL_SECONDS", "0")
        uncached = client.get("/api/campaigns?include_finished=true")
        assert uncached.headers["X-Hub-Cache"] == "off"

        monkeypatch.setenv("CAMPAIGNS_LIST_CACHE_TTL_SECONDS", "30")
        counter, stop = _count_queries(engine)
        try:
            first = client.get("/api/campaigns?include_finished=true")
            cold_queries = counter["n"]
            counter["n"] = 0
            second = client.get("/api/campaigns?all=true")  # alias shares the entry
            warm_queries = counter["n"]
        finally:
            stop()

        assert first.headers["X-Hub-Cache"] == "miss"
        assert second.headers["X-Hub-Cache"] == "hit"
        assert first.get_json() == uncached.get_json() == second.get_json()
        assert cold_queries > 0
        assert warm_queries == 0

    def test_warm_call_is_faster_than_cold(self, client, monkeypatch):
        _seed(client, 3)
        real = campaigns_bp_module.get_campaigns

        def slow(*args, **kwargs):
            time.sleep(0.3)
            return real(*args, **kwargs)

        monkeypatch.setattr(campaigns_bp_module, "get_campaigns", slow)
        t0 = time.monotonic()
        client.get("/api/campaigns")
        cold = time.monotonic() - t0
        t0 = time.monotonic()
        client.get("/api/campaigns")
        warm = time.monotonic() - t0
        assert cold >= 0.3
        assert warm < 0.1

    def test_write_invalidates(self, client):
        _seed(client, 1)
        assert len(client.get("/api/campaigns").get_json()) == 1
        client.post("/api/campaign/create", json={"title": "New Artist - New Song", "budget": 1})
        resp = client.get("/api/campaigns")
        assert resp.headers["X-Hub-Cache"] == "miss"
        assert len(resp.get_json()) == 2

    def test_stale_entry_served_instantly_then_refreshed(self, client, monkeypatch):
        _seed(client, 1)
        client.get("/api/campaigns")
        key = ("active", "")
        stamp, payload = campaigns_bp_module._LIST_CACHE[key]
        campaigns_bp_module._LIST_CACHE[key] = (stamp - 60, payload)  # past 30 s TTL, inside max age

        # In-memory SQLite can't be used from the refresh thread; stub the build.
        monkeypatch.setattr(campaigns_bp_module, "_build_campaign_list", lambda *a: [{"slug": "fresh"}])
        resp = client.get("/api/campaigns")
        assert resp.headers["X-Hub-Cache"] == "stale"
        assert resp.get_json() == payload
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and campaigns_bp_module._LIST_CACHE[key][0] == stamp - 60:
            time.sleep(0.02)
        assert campaigns_bp_module._LIST_CACHE[key][0] > stamp - 60
        assert campaigns_bp_module._LIST_CACHE[key][1] == [{"slug": "fresh"}]

    def test_search_and_completion_keys_do_not_mix(self, client):
        _seed(client, 2)
        both = client.get("/api/campaigns").get_json()
        one = client.get("/api/campaigns?search=artist 0").get_json()
        assert len(both) == 2 and len(one) == 1
        assert client.get("/api/campaigns?active=false").get_json() == []

    def test_cache_is_bounded(self, client):
        for i in range(campaigns_bp_module._LIST_CACHE_MAX_KEYS + 5):
            client.get(f"/api/campaigns?search=q{i}")
        assert len(campaigns_bp_module._LIST_CACHE) <= campaigns_bp_module._LIST_CACHE_MAX_KEYS
