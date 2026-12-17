"""FAILURES #23: the upstream answers the scrape reads keep the shape our code
relies on. Fixtures in tests/fixtures/contracts/ are recorded field-for-field
from live answers (values faked). A drifted answer is refused and reported,
never read as an empty or partial list."""
import ast
import copy
import json
import re
from pathlib import Path

import pytest

from campaign_manager.services import alert_route, cobrand, cobrand_outcomes, contracts, tidestracker

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "contracts"


def _json(name):
    return json.loads((FIX / name).read_text())


class _Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code, self.ok = payload, status, status == 200
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


@pytest.fixture(autouse=True)
def _clean():
    contracts.take()
    tidestracker._tracker_videos_cache.clear()
    cobrand_outcomes._SUBMISSIONS_CACHE.clear()
    yield
    contracts.take()


def _serve_tracker(monkeypatch, pages):
    def get(url, params=None, **_k):
        return _Resp(pages[(params or {}).get("cursor", "")])
    monkeypatch.setattr(tidestracker._requests, "get", get)


def test_tracker_pages_follow_the_recorded_contract(monkeypatch):
    _serve_tracker(monkeypatch, {"": _json("tracker_page1.json"), "c2": _json("tracker_page2.json")})
    out = tidestracker.get_tracked_videos("trk_fake", force=True)
    assert out["ok"] is True and out["count"] == 3 and len(out["video_ids"]) == 3
    assert contracts.take() == {}


def _full(p):
    p["videos"] = (p["videos"] * contracts.TRACKER_PAGE_SIZE)[:contracts.TRACKER_PAGE_SIZE]
    return p


@pytest.mark.parametrize("drift", [
    lambda p: _full(p).pop("next_cursor"),                     # paging renamed: would stop at page one
    lambda p: p.__setitem__("items", p.pop("videos")),         # list renamed: would read as empty
    lambda p: [v.__setitem__("url", v.pop("video_url")) for v in p["videos"]],
])
def test_a_drifted_tracker_answer_is_refused_and_reported(monkeypatch, drift):
    page1 = _json("tracker_page1.json")
    drift(page1)
    _serve_tracker(monkeypatch, {"": page1, "c2": _json("tracker_page2.json")})
    out = tidestracker.get_tracked_videos("trk_fake", force=True)
    assert out["ok"] is False and out["error"].startswith("contract:")
    assert list(contracts.take()) == ["tidestracker_public"]


def test_cobrand_share_page_follows_the_recorded_contract():
    stats = cobrand.parse_next_data((FIX / "cobrand_share_page.html").read_text())
    assert stats["live_submission_count"] == 12
    assert stats["activations"][0]["social_sounds"][0]["id_platform"] == "7700000000000000001"
    assert contracts.take() == {}


def test_a_drifted_cobrand_share_page_is_unknown_not_zero():
    html = (FIX / "cobrand_share_page.html").read_text().replace('"live_submission_count"', '"liveSubmissions"')
    assert cobrand.parse_next_data(html) is None
    assert list(contracts.take()) == ["cobrand_share_page"]


def _serve_submissions(monkeypatch, pages):
    def post(url, json=None, **_k):
        return _Resp(pages[(json or {}).get("cursor", "")])
    monkeypatch.setattr(cobrand_outcomes.requests, "post", post)


SHARE = "https://music.cobrand.com/promote/promo_fake/share/?token=fake"


def test_cobrand_submissions_follow_the_recorded_contract(monkeypatch):
    _serve_submissions(monkeypatch, {"": _json("cobrand_submissions_page1.json"),
                                     "cur2": _json("cobrand_submissions_page2.json")})
    subs = cobrand_outcomes.fetch_submissions(SHARE)
    assert [s["username"] for s in subs] == ["creator1", "creator2", "creator3"]
    assert subs[2]["views"] == 6000 and contracts.take() == {}


@pytest.mark.parametrize("drift", [
    lambda p: p.__setitem__("pagination", p.pop("links")),
    lambda p: p["items"][0]["social_content"].__setitem__("views", p["items"][0]["social_content"].pop("play_count")),
])
def test_drifted_cobrand_submissions_are_refused_not_partial(monkeypatch, drift):
    page1 = _json("cobrand_submissions_page1.json")
    drift(page1)
    _serve_submissions(monkeypatch, {"": page1, "cur2": _json("cobrand_submissions_page2.json")})
    assert cobrand_outcomes.fetch_submissions(SHARE) == []
    assert list(contracts.take()) == ["cobrand_submissions"]


def test_a_contract_problem_reaches_a_person_and_clears_by_itself():
    summary = {"contract_problems": {"tidestracker_public": ["tracker page has no 'next_cursor'"]}}
    alerts = alert_route.collect(summary)
    (key, text), = alerts.items()
    assert key == "hub-contract-tidestracker_public" and "next_cursor" in text and "Next step" in text
    assert alert_route.collect({"contract_problems": {}}) == {}  # a clean run lets route() clear it


# --- the schema check covers exactly the tables the scrape uses -------------

def _scrape_tables():
    models = {}
    for node in ast.parse((ROOT / "campaign_manager/models.py").read_text()).body:
        if isinstance(node, ast.ClassDef):
            for st in node.body:
                if isinstance(st, ast.Assign) and any(getattr(t, "id", "") == "__tablename__" for t in st.targets):
                    models[node.name] = st.value.value
    funcs = {n.name: n for n in ast.parse((ROOT / "campaign_manager/db.py").read_text()).body
             if isinstance(n, ast.FunctionDef)}
    modules = ["scripts/pi_active_campaigns_scrape.py", "campaign_manager/services/scheduler.py",
               "campaign_manager/services/account_health.py", "campaign_manager/services/sound_heal.py",
               "campaign_manager/services/run_health.py", "campaign_manager/services/matching.py",
               "campaign_manager/services/tidestracker.py", "campaign_manager/services/tracker_discovery.py",
               "campaign_manager/services/alert_route.py"]
    todo, used = [], set()
    for m in modules:
        src = (ROOT / m).read_text()
        todo += [f for f in re.findall(r"\b_?db(?:_module)?\.(\w+)\(", src) if f in funcs]
        used |= {c for c in re.findall(r"\b([A-Z]\w+)\b", src) if c in models}
    seen = set()
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        for n in ast.walk(funcs[f]):
            name = n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else None
            if name in models:
                used.add(name)
            if isinstance(n, ast.Name) and n.id in funcs:
                todo.append(n.id)
    return {models[m] for m in used}


def test_scrape_tables_cover_every_table_the_scrape_touches():
    from campaign_manager import db
    missing = _scrape_tables() - db.SCRAPE_TABLES
    assert not missing, f"add to db.SCRAPE_TABLES: {sorted(missing)}"


def test_a_website_only_table_never_stops_the_scrape(monkeypatch):
    from sqlalchemy import create_engine, text
    from campaign_manager import db
    engine = create_engine("sqlite://")
    db.Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE niches"))
    monkeypatch.setattr(db, "_engine", engine)
    assert "niches" not in db.SCRAPE_TABLES
    assert db.schema_drift(db.SCRAPE_TABLES) == {}
    assert db.schema_drift() == {"niches": ["<table>"]}


def test_the_stats_pull_refuses_a_drifted_tracker_page(monkeypatch):
    from campaign_manager.services import tides_tracker
    page = _full(_json("tracker_page1.json"))
    page.pop("next_cursor")
    monkeypatch.setattr(tides_tracker, "_fetch_page", lambda *_a, **_k: (page, 200))
    out = tides_tracker.fetch_campaign_submissions("0b6f3c1e-1d2a-4f5b-9c8d-7e6f5a4b3c2d")
    assert out.ok is False and out.error_kind == "contract"
    assert list(contracts.take()) == ["tidestracker_public"]


def test_the_stats_pull_keeps_its_url_aliases(monkeypatch):
    from campaign_manager.services import tides_tracker
    page = _json("tracker_page2.json")
    for v in page["videos"]:
        v["url"] = v.pop("video_url")
    monkeypatch.setattr(tides_tracker, "_fetch_page", lambda *_a, **_k: (page, 200))
    assert tides_tracker.fetch_campaign_submissions("0b6f3c1e-1d2a-4f5b-9c8d-7e6f5a4b3c2d").ok is True
    assert contracts.take() == {}
