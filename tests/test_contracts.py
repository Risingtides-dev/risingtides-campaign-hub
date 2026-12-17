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

_ENTRY = "scripts/pi_active_campaigns_scrape.py"
_PKG = "campaign_manager"


def _modname(root, path):
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


class _Mod:
    def __init__(self, name, tree):
        self.name, self.tree = name, tree
        self.funcs = {}
        self.classes = {}
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.funcs[n.name] = n
            elif isinstance(n, ast.ClassDef):
                self.classes[n.name] = n


def _aliases(node, mods):
    """name -> (module, attr or '') for every import inside `node`."""
    out = {}
    for n in ast.walk(node):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name in mods:
                    out[a.asname or a.name] = (a.name, "")
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            for a in n.names:
                full = f"{n.module}.{a.name}"
                if full in mods:
                    out[a.asname or a.name] = (full, "")
                elif n.module in mods:
                    out[a.asname or a.name] = (n.module, a.name)
    return out


def scrape_path_tables(root):
    """(tables, modules) reachable by call from the scrape script: every
    function it calls, every function those call, across the package, and the
    model tables they name. A new file on the scrape path is found by itself."""
    mods = {}
    for p in sorted((root / _PKG).rglob("*.py")):
        mods[_modname(root, p)] = _Mod(_modname(root, p), ast.parse(p.read_text()))
    entry = _Mod("__scrape__", ast.parse((root / _ENTRY).read_text()))
    mods["__scrape__"] = entry

    models = mods[f"{_PKG}.models"]
    table_of = {}
    for cname, c in models.classes.items():
        for st in c.body:
            if isinstance(st, ast.Assign) and any(getattr(t, "id", "") == "__tablename__" for t in st.targets):
                table_of[cname] = st.value.value

    module_aliases = {m: _aliases(mods[m].tree, mods) for m in mods}
    seen = set()
    todo = [("__scrape__", "")] + [("__scrape__", f) for f in entry.funcs]
    tables = set()
    reached = set()

    def visit(mod, name):
        if (mod, name) in seen or mod not in mods:
            return
        m = mods[mod]
        if mod == f"{_PKG}.models" and name in table_of:
            tables.add(table_of[name])
        elif name and name in m.funcs:
            todo.append((mod, name))
        elif name and name in m.classes:
            todo.append((mod, "class:" + name))

    while todo:
        mod, name = todo.pop()
        if (mod, name) in seen:
            continue
        seen.add((mod, name))
        reached.add(mod)
        m = mods[mod]
        if name == "":
            node = ast.Module(body=[n for n in m.tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], type_ignores=[])
        elif name.startswith("class:"):
            node = m.classes[name[6:]]
        else:
            node = m.funcs[name]
        aliases = dict(module_aliases[mod])
        aliases.update(_aliases(node, mods))
        for n in ast.walk(node):
            if isinstance(n, ast.Name):
                if n.id in m.funcs or n.id in m.classes:
                    visit(mod, n.id)
                if mod == f"{_PKG}.models" and n.id in table_of:
                    tables.add(table_of[n.id])
                if n.id in aliases:
                    tm, attr = aliases[n.id]
                    if attr:
                        visit(tm, attr)
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases:
                tm, attr = aliases[n.value.id]
                if not attr:
                    visit(tm, n.attr)
    return tables, reached


def test_scrape_tables_cover_every_table_the_scrape_touches():
    from campaign_manager import db
    reached, modules = scrape_path_tables(ROOT)
    # Harness check: the walk must reach the refresh itself, or a broken walk
    # would pass by finding nothing.
    assert {"campaigns", "matched_videos", "cron_log"} <= reached
    assert "campaign_manager.services.scheduler" in modules
    missing = reached - db.SCRAPE_TABLES
    assert not missing, f"add to db.SCRAPE_TABLES: {sorted(missing)}"


def test_the_table_walk_finds_a_new_file_on_the_scrape_path(tmp_path):
    pkg = tmp_path / "campaign_manager"
    (pkg / "services").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "services" / "__init__.py").write_text("")
    (pkg / "models.py").write_text(
        "class Campaign:\n    __tablename__ = 'campaigns'\n"
        "class Brand:\n    __tablename__ = 'brand_new_table'\n"
        "class Unused:\n    __tablename__ = 'never_touched'\n")
    (pkg / "db.py").write_text(
        "from campaign_manager.models import Campaign, Brand\n"
        "def get_campaigns():\n    return Campaign\n"
        "def get_brand():\n    return Brand\n")
    (pkg / "services" / "new_step.py").write_text(
        "from campaign_manager import db as _db\n"
        "def run():\n    return _db.get_brand()\n")
    (tmp_path / "scripts" / "pi_active_campaigns_scrape.py").write_text(
        "def main():\n"
        "    from campaign_manager import db as _db\n"
        "    from campaign_manager.services.new_step import run\n"
        "    _db.get_campaigns(); run()\n")
    reached, modules = scrape_path_tables(tmp_path)
    assert reached == {"campaigns", "brand_new_table"}
    assert "campaign_manager.services.new_step" in modules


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


def test_a_stats_pull_format_change_reaches_the_alert_route_and_clears(monkeypatch):
    from campaign_manager.services import scheduler
    monkeypatch.setattr(scheduler._db, "stats_pull_staleness", lambda: None)
    monkeypatch.setattr(scheduler._db, "stats_pull_contract_problems",
                        lambda: ["contract: tidestracker_public changed shape: full tracker page has no 'next_cursor'"])
    summary = {"contract_problems": scheduler._contract_problems()}
    (key, text), = alert_route.collect(summary).items()
    assert key == "hub-contract-tidestracker_stats_pull" and "next_cursor" in text
    monkeypatch.setattr(scheduler._db, "stats_pull_contract_problems", lambda: [])
    assert alert_route.collect({"contract_problems": scheduler._contract_problems()}) == {}


def test_an_unreadable_stats_pull_log_is_reported_not_skipped(monkeypatch):
    from campaign_manager.services import scheduler

    def boom():
        raise RuntimeError("db gone")
    monkeypatch.setattr(scheduler._db, "stats_pull_contract_problems", boom)
    assert "unknown" in scheduler._contract_problems()["tidestracker_stats_pull"][0]


def test_stats_pull_problems_come_from_the_newest_pull_row(monkeypatch):
    from datetime import datetime, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from campaign_manager import db
    from campaign_manager.models import TidesTrackerSyncLog
    engine = create_engine("sqlite://")
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_SessionLocal", sessionmaker(bind=engine))
    assert db.stats_pull_contract_problems() == []
    now = datetime.now(timezone.utc)
    bad = [{"tracker_id": "t1", "error_kind": "contract", "detail": "contract: tidestracker_public changed shape"},
           {"tracker_id": "t2", "error_kind": "timeout", "detail": "slow"}]
    s = db.get_session()
    s.add(TidesTrackerSyncLog(started_at=now, sync_type="pull", errors=bad))
    s.commit()
    assert db.stats_pull_contract_problems() == ["contract: tidestracker_public changed shape"]
    s.add(TidesTrackerSyncLog(started_at=now, sync_type="pull", errors=[{"tracker_id": "t1", "error_kind": "ok"}]))
    s.commit()
    s.close()
    assert db.stats_pull_contract_problems() == []  # the first clean pull closes it


def _pull_log(monkeypatch, minutes_ago):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from campaign_manager import db
    from campaign_manager.models import TidesTrackerSyncLog
    engine = create_engine("sqlite://")
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_SessionLocal", sessionmaker(bind=engine))
    now = datetime.now(timezone.utc)
    s = db.get_session()
    for m in sorted(minutes_ago, reverse=True):  # oldest first, so the newest has the highest id
        s.add(TidesTrackerSyncLog(started_at=now - timedelta(minutes=m), sync_type="pull", errors=[]))
    s.commit()
    s.close()
    return db, now


def test_a_stopped_stats_pull_is_stale(monkeypatch):
    db, now = _pull_log(monkeypatch, [300, 345, 380, 420, 450])  # pulls every ~35 min, then none for 5 h
    assert "300 min old" in db.stats_pull_staleness(now)


def test_an_on_time_stats_pull_is_not_stale(monkeypatch):
    db, now = _pull_log(monkeypatch, [50, 120, 160, 190])  # one slow gap (70 min) is normal jitter
    assert db.stats_pull_staleness(now) is None


def test_no_stats_pull_at_all_is_stale(monkeypatch):
    db, now = _pull_log(monkeypatch, [])
    assert db.stats_pull_staleness(now) == "no tracker stats pull has been logged"


def test_a_stale_stats_pull_alerts_and_clears_on_the_next_fresh_pull(monkeypatch):
    from campaign_manager.services import scheduler
    monkeypatch.setattr(scheduler._db, "stats_pull_contract_problems", lambda: [])
    monkeypatch.setattr(scheduler._db, "stats_pull_staleness", lambda: "newest tracker stats pull is 300 min old")
    (key, text), = alert_route.collect({"contract_problems": scheduler._contract_problems()}).items()
    assert key == "hub-contract-tidestracker_stats_pull_stale" and "300 min old" in text and "Next step" in text
    monkeypatch.setattr(scheduler._db, "stats_pull_staleness", lambda: None)
    assert alert_route.collect({"contract_problems": scheduler._contract_problems()}) == {}
