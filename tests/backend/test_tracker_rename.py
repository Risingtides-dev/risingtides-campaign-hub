"""Tracker rename via the guarded TidesTracker API (issue #348)."""
from __future__ import annotations
import pytest
import campaign_manager.services.tidestracker as _tt
import campaign_manager.blueprints.trackers as _bp
import campaign_manager.db as _real_db

_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_CFG = ("http://api", "svc-key", "http://base")
_GOOD_HDR = {"X-Hub-Write-Key": "test-write-key-at-least-32-characters"}


class _Resp:
    def __init__(self, status=200, body=None, is_redirect=False):
        self.status_code, self._body, self.is_redirect = status, body or {}, is_redirect
    def raise_for_status(self):
        if self.status_code >= 400:
            raise _tt._requests.HTTPError(response=self)
    def json(self): return self._body


def _wrap(uuid, name, override, rev):
    return {"campaign": {"id": uuid, "name": name, "display_name_override": override, "revision": rev}}

def _stub_rename(monkeypatch, result_or_exc):
    if isinstance(result_or_exc, Exception):
        monkeypatch.setattr(_bp, "set_tracker_display_name",
                            lambda *a, **kw: (_ for _ in ()).throw(result_or_exc))
    else:
        monkeypatch.setattr(_bp, "set_tracker_display_name", lambda *a, **kw: result_or_exc)

def _seq(monkeypatch, *resps):
    s, i = list(resps), [0]
    def g(*a, **kw): r = s[min(i[0], len(s)-1)]; i[0] += 1; return r
    monkeypatch.setattr(_tt._requests, "get", g)


@pytest.fixture
def _env_key(monkeypatch): monkeypatch.setenv("HUB_WRITE_KEY", "test-write-key-at-least-32-characters")

@pytest.fixture
def _detail_ok(monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    monkeypatch.setattr(_tt._requests, "get",
        lambda *a, **kw: _Resp(body=_wrap(_UUID, "My Tracker", None, 2)))


def test_detail_ok(app, monkeypatch, _detail_ok):
    with app.app_context(): d = _tt._campaign_detail(_UUID)
    assert d == {"uuid": _UUID, "canonical_name": "My Tracker",
                 "display_name_override": None, "effective_name": "My Tracker", "revision": 2}

def test_detail_uppercase_uuid_normalized(app, monkeypatch, _detail_ok):
    with app.app_context(): d = _tt._campaign_detail(_UUID.upper())
    assert d["uuid"] == _UUID

@pytest.mark.parametrize("tid,code", [("not-a-uuid", 400), ("", 400)])
def test_detail_invalid_uuid_raises(app, monkeypatch, tid, code):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    with app.app_context():
        with pytest.raises(_tt.TidesTrackerError) as ei: _tt._campaign_detail(tid)
    assert ei.value.status_code == code

def test_detail_redirect_raises_502(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    monkeypatch.setattr(_tt._requests, "get", lambda *a, **kw: _Resp(status=301, is_redirect=True))
    with app.app_context():
        with pytest.raises(_tt.TidesTrackerError) as ei: _tt._campaign_detail(_UUID)
    assert ei.value.status_code == 502

@pytest.mark.parametrize("body,desc", [
    (_wrap("00000000-0000-0000-0000-000000000000", "Name", None, 1), "wrong-uuid"),
    (_wrap(_UUID, "", None, 1), "blank-canonical"),
    ({"campaign": {"id": _UUID, "name": "X", "display_name_override": None, "revision": -1}}, "neg-rev"),
    ({"campaign": {"id": _UUID, "name": "X", "display_name_override": None, "revision": "bad"}}, "str-rev"),
])
def test_detail_validation_raises_502(app, monkeypatch, body, desc):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    monkeypatch.setattr(_tt._requests, "get", lambda *a, **kw: _Resp(body=body))
    with app.app_context():
        with pytest.raises(_tt.TidesTrackerError) as ei: _tt._campaign_detail(_UUID)
    assert ei.value.status_code == 502


def test_rename_noop_no_patch(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", "Same", 3)))
    patched = []
    monkeypatch.setattr(_tt._requests, "patch", lambda *a, **kw: patched.append(1))
    with app.app_context():
        result = _tt.set_tracker_display_name(_UUID, "Same")
    assert not patched and result["display_name_override"] == "Same"

def test_rename_cas_payload_and_confirms(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", None, 3)),
                      _Resp(body=_wrap(_UUID, "T", "New Name", 4)))
    sent = {}
    monkeypatch.setattr(_tt._requests, "patch",
        lambda url, json=None, **kw: (sent.update(json), _Resp())[1])
    with app.app_context():
        r = _tt.set_tracker_display_name(_UUID, "New Name")
    assert sent == {"display_name_override": "New Name", "expected_revision": 3}
    assert r["effective_name"] == "New Name" and r["revision"] == 4

@pytest.mark.parametrize("patch_resp,desc", [
    (_Resp(status=409), "conflict-409"),
    (_Resp(status=301, is_redirect=True), "redirect"),
])
def test_rename_patch_errors(app, monkeypatch, patch_resp, desc):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", None, 3)))
    monkeypatch.setattr(_tt._requests, "patch", lambda *a, **kw: patch_resp)
    with app.app_context():
        with pytest.raises(_tt.TidesTrackerError) as ei:
            _tt.set_tracker_display_name(_UUID, "X")
    assert ei.value.status_code in (409, 502)

def test_rename_timeout_reconciles_no_replay(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", None, 3)),
                      _Resp(body=_wrap(_UUID, "T", "X", 4)))
    patches = [0]
    def _timeout(*a, **kw): patches[0] += 1; raise _tt._requests.Timeout()
    monkeypatch.setattr(_tt._requests, "patch", _timeout)
    with app.app_context():
        r = _tt.set_tracker_display_name(_UUID, "X")
    assert patches[0] == 1 and r["effective_name"] == "X"

def test_rename_timeout_unconfirmed_fails_closed(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", None, 3)),
                      _Resp(body=_wrap(_UUID, "T", None, 3)))
    monkeypatch.setattr(_tt._requests, "patch",
        lambda *a, **kw: (_ for _ in ()).throw(_tt._requests.Timeout()))
    with app.app_context():
        with pytest.raises(_tt.TidesTrackerError) as ei:
            _tt.set_tracker_display_name(_UUID, "X")
    assert ei.value.status_code == 502

def test_clear_effective_is_canonical(app, monkeypatch):
    monkeypatch.setattr(_tt, "_config", lambda: _CFG)
    _seq(monkeypatch, _Resp(body=_wrap(_UUID, "T", "Override", 5)),
                      _Resp(body=_wrap(_UUID, "T", None, 6)))
    monkeypatch.setattr(_tt._requests, "patch", lambda *a, **kw: _Resp())
    with app.app_context():
        r = _tt.set_tracker_display_name(_UUID, None)
    assert r["display_name_override"] is None and r["effective_name"] == "T"


def test_route_rename_ok(app, client, db, monkeypatch, _env_key):
    confirmed = {"uuid": _UUID, "canonical_name": "T", "display_name_override": "New",
                 "effective_name": "New", "revision": 4}
    _stub_rename(monkeypatch, confirmed)
    resp = client.patch("/api/trackers/" + _UUID, json={"name": "New"}, headers=_GOOD_HDR)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["name"] == "New" and body["id"] == _UUID

def test_route_uppercase_uuid_lowercased(app, client, db, monkeypatch, _env_key):
    confirmed = {"uuid": _UUID, "canonical_name": "T", "display_name_override": "X",
                 "effective_name": "X", "revision": 2}
    _stub_rename(monkeypatch, confirmed)
    resp = client.patch("/api/trackers/" + _UUID.upper(), json={"name": "X"}, headers=_GOOD_HDR)
    assert resp.status_code == 200 and resp.get_json()["id"] == _UUID

def test_route_clear_caches_canonical(app, client, db, monkeypatch, _env_key):
    confirmed = {"uuid": _UUID, "canonical_name": "My Tracker",
                 "display_name_override": None, "effective_name": "My Tracker", "revision": 4}
    _stub_rename(monkeypatch, confirmed)
    resp = client.patch("/api/trackers/" + _UUID, json={"name": None}, headers=_GOOD_HDR)
    assert resp.status_code == 200
    assert _real_db.get_tracker_names().get(_UUID) == "My Tracker"

@pytest.mark.parametrize("hdr,code,has_key", [
    ({}, 503, False),
    ({"X-Hub-Write-Key": ""}, 401, True),
    ({"X-Hub-Write-Key": "wrong"}, 401, True),
])
def test_route_auth_failures_no_writes(app, client, db, monkeypatch, hdr, code, has_key):
    if has_key:
        monkeypatch.setenv("HUB_WRITE_KEY", "test-write-key-at-least-32-characters")
    else:
        monkeypatch.delenv("HUB_WRITE_KEY", raising=False)
    wrote = []
    monkeypatch.setattr(_real_db, "set_tracker_name", lambda *a, **kw: wrote.append(1))
    resp = client.patch("/api/trackers/" + _UUID, json={"name": "X"}, headers=hdr)
    assert resp.status_code == code and not wrote

def test_route_mixed_name_and_group_rejected(app, client, db, monkeypatch, _env_key):
    resp = client.patch("/api/trackers/" + _UUID,
                        json={"name": "X", "group_id": 1}, headers=_GOOD_HDR)
    assert resp.status_code == 400

@pytest.mark.parametrize("bad_name", ["a" * 256, "bad\x00ctrl"])
def test_route_invalid_name_rejected(app, client, db, monkeypatch, _env_key, bad_name):
    resp = client.patch("/api/trackers/" + _UUID, json={"name": bad_name}, headers=_GOOD_HDR)
    assert resp.status_code == 400

def test_route_conflict_propagated(app, client, db, monkeypatch, _env_key):
    _stub_rename(monkeypatch, _tt.TidesTrackerError("conflict", status_code=409))
    resp = client.patch("/api/trackers/" + _UUID, json={"name": "X"}, headers=_GOOD_HDR)
    assert resp.status_code == 409

def test_route_cache_failure_returns_503(app, client, db, monkeypatch, _env_key):
    confirmed = {"uuid": _UUID, "canonical_name": "T", "display_name_override": "New",
                 "effective_name": "New", "revision": 4}
    _stub_rename(monkeypatch, confirmed)
    monkeypatch.setattr(_real_db, "set_tracker_name",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db down")))
    resp = client.patch("/api/trackers/" + _UUID, json={"name": "New"}, headers=_GOOD_HDR)
    assert resp.status_code == 503 and resp.get_json()["code"] == "cache_write_failed"
