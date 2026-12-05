"""Tests for the Hub read gate (install_read_gate)."""
import pytest
from flask import jsonify

from campaign_manager import create_app
from campaign_manager.utils import hub_auth

HUB = "https://campaignhub.risingtidesviral.com"
STAFF_DIRECT = "https://staff-direct.example.test"

# Matches the conftest.py HUB_WRITE_KEY set globally in os.environ.
WRITE_KEY = "test-hub-write-key-xxxxxxxxxxxxxxxx"
AUTH = {"X-Hub-Write-Key": WRITE_KEY}
WRONG_AUTH = {"X-Hub-Write-Key": "wrong-key-xxxxxxxxxxxxxxxxxxxxxxx"}


def _base_config(**overrides):
    return {
        "DATABASE_URL": "",
        "TESTING": True,
        "SCHEDULER_ENABLED": False,
        "HUB_STAFF_AUTH_ENABLED": False,
        **overrides,
    }


@pytest.fixture(autouse=True)
def _reset_limiter():
    hub_auth._failure_limiter.reset()
    yield
    hub_auth._failure_limiter.reset()


def _add_sentinels(app):
    """Replace view functions that would hit DB or external services with no-op sentinels."""
    app.view_functions["campaigns.api_paypal"] = lambda username: jsonify({"paypal": "test"})
    app.view_functions["campaigns.get_cobrand_raw"] = lambda slug: jsonify({"raw": "data"})
    app.view_functions["slack_events.slack_debug"] = lambda: jsonify({"debug": True})
    app.view_functions["campaigns.list_campaigns"] = lambda: jsonify([])
    app.view_functions["campaigns.list_campaign_captions"] = lambda: jsonify([])


@pytest.fixture
def gate_app(db, monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", WRITE_KEY)
    app = create_app(_base_config())
    _add_sentinels(app)
    return app


@pytest.fixture
def opt_in_app(db, monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", WRITE_KEY)
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "1")
    app = create_app(_base_config())
    _add_sentinels(app)
    return app


# ---------------------------------------------------------------------------
# Always-keyed reads: 401 / 503 / 200
# ---------------------------------------------------------------------------

ALWAYS_KEYED = [
    "/api/paypal/creator1",
    "/api/campaign/test-slug/cobrand/raw",
    "/api/webhooks/slack/debug",
]


@pytest.mark.parametrize("path", ALWAYS_KEYED)
def test_always_keyed_reads_reject_missing_key(gate_app, path):
    r = gate_app.test_client().get(path, base_url=HUB)
    assert r.status_code == 401
    assert r.get_json()["code"] == "unauthorized"


@pytest.mark.parametrize("path", ALWAYS_KEYED)
def test_always_keyed_reads_reject_wrong_key(gate_app, path):
    r = gate_app.test_client().get(path, base_url=HUB, headers=WRONG_AUTH)
    assert r.status_code == 401


@pytest.mark.parametrize("path", ALWAYS_KEYED)
def test_always_keyed_reads_authorized(gate_app, path):
    r = gate_app.test_client().get(path, base_url=HUB, headers=AUTH)
    assert r.status_code == 200


@pytest.mark.parametrize("path", ALWAYS_KEYED)
def test_always_keyed_head_also_gated(gate_app, path):
    client = gate_app.test_client()
    assert client.head(path, base_url=HUB).status_code == 401
    assert client.head(path, base_url=HUB, headers=AUTH).status_code == 200


def test_always_keyed_unconfigured_key_returns_503(gate_app, monkeypatch):
    monkeypatch.delenv("HUB_WRITE_KEY", raising=False)
    r = gate_app.test_client().get(ALWAYS_KEYED[0], base_url=HUB)
    assert r.status_code == 503
    assert r.get_json()["code"] == "hub_write_unconfigured"


def test_always_keyed_short_key_returns_503(gate_app, monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", "tooshort")
    r = gate_app.test_client().get(ALWAYS_KEYED[0], base_url=HUB)
    assert r.status_code == 503


# ---------------------------------------------------------------------------
# OPTIONS and non-read methods are always untouched by the read gate
# ---------------------------------------------------------------------------

def test_options_not_gated(gate_app):
    r = gate_app.test_client().options("/api/paypal/someone", base_url=HUB)
    assert r.status_code != 401


def test_post_not_blocked_by_read_gate(gate_app):
    # POST to a create endpoint: read gate skips non-GET/HEAD methods entirely.
    r = gate_app.test_client().post("/api/campaign/create", base_url=HUB, json={})
    # May be 400 or similar from the route, but NOT a 503 from hub_write_unconfigured.
    assert r.get_json().get("code") != "hub_write_unconfigured"


# ---------------------------------------------------------------------------
# Health is always outside the gate
# ---------------------------------------------------------------------------

def test_health_exempt_even_when_opt_in(opt_in_app):
    r = opt_in_app.test_client().get("/health", base_url=HUB)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Optional read gate: off by default
# ---------------------------------------------------------------------------

def test_other_reads_open_when_flag_unset(gate_app, monkeypatch):
    monkeypatch.delenv("HUB_READ_KEY_REQUIRED", raising=False)
    client = gate_app.test_client()
    assert client.get("/api/campaigns", base_url=HUB).status_code == 200
    assert client.get("/api/inbox", base_url=HUB).status_code == 200


@pytest.mark.parametrize("flag_value", ["1", "true", "yes"])
def test_opt_in_flag_truthy_values(db, monkeypatch, flag_value):
    monkeypatch.setenv("HUB_WRITE_KEY", WRITE_KEY)
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", flag_value)
    app = create_app(_base_config())
    _add_sentinels(app)
    r = app.test_client().get("/api/inbox", base_url=HUB)
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Optional read gate: opt-in gating
# ---------------------------------------------------------------------------

def test_opt_in_gates_non_worker_reads(opt_in_app):
    r = opt_in_app.test_client().get("/api/inbox", base_url=HUB)
    assert r.status_code == 401
    assert r.get_json()["code"] == "unauthorized"


def test_opt_in_allows_authed_reads(opt_in_app):
    r = opt_in_app.test_client().get("/api/inbox", base_url=HUB, headers=AUTH)
    assert r.status_code == 200


def test_opt_in_head_also_gated(opt_in_app):
    client = opt_in_app.test_client()
    assert client.head("/api/inbox", base_url=HUB).status_code == 401
    assert client.head("/api/inbox", base_url=HUB, headers=AUTH).status_code == 200


# ---------------------------------------------------------------------------
# Worker paths exempt from the Hub key (not from staff auth or redaction)
# ---------------------------------------------------------------------------

WORKER_PATHS = [
    "/api/campaigns",
    "/api/campaigns/captions",
]


@pytest.mark.parametrize("path", WORKER_PATHS)
def test_worker_paths_no_key_needed(opt_in_app, path):
    r = opt_in_app.test_client().get(path, base_url=HUB)
    assert r.status_code == 200


@pytest.mark.parametrize("path,qs", [
    ("/api/campaigns", "tab=active&sort=date"),
    ("/api/campaigns/captions", "format=json"),
])
def test_worker_paths_query_strings_dont_affect_exemption(opt_in_app, path, qs):
    r = opt_in_app.test_client().get(f"{path}?{qs}", base_url=HUB)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Independently authenticated endpoints exempt from the read key
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "/api/auth/session",        # staff_auth.session — always 200
    "/api/payouts/admin/creators",   # payouts.admin_creators — own payout admin key
    "/api/payouts/admin/queue",      # payouts.admin_queue — own payout admin key
    "/api/payouts/admin/batches",    # payout_batches.list_batches — own payout admin key
])
def test_own_auth_reads_not_blocked_by_hub_read_key(opt_in_app, path):
    r = opt_in_app.test_client().get(path, base_url=HUB)
    # Read gate would return {"code": "unauthorized"} with 401. Own-auth responds differently.
    data = r.get_json() or {}
    assert data.get("code") != "unauthorized"


# ---------------------------------------------------------------------------
# Staff auth 401 takes precedence over read-gate 401 on both hostnames
# ---------------------------------------------------------------------------

@pytest.fixture
def staff_gate_app(db, monkeypatch):
    monkeypatch.setenv("HUB_WRITE_KEY", WRITE_KEY)
    monkeypatch.setenv("HUB_READ_KEY_REQUIRED", "1")
    app = create_app(_base_config(
        HUB_STAFF_AUTH_ENABLED=True,
        HUB_STAFF_PASSWORD="team-password-1",
        HUB_STAFF_SERVICE_GRANTS="{}",
        HUB_STAFF_OPEN_OPERATIONS="[]",
    ))
    _add_sentinels(app)
    return app


@pytest.mark.parametrize("origin", [HUB, STAFF_DIRECT])
def test_staff_auth_401_precedes_read_gate_on_both_hostnames(staff_gate_app, origin):
    # No staff session and no Hub key. Staff auth runs first and returns 401
    # with the sign-in header; the read gate hook never fires.
    r = staff_gate_app.test_client().get("/api/inbox", base_url=origin)
    assert r.status_code == 401
    # Staff auth sets X-Hub-Auth: sign-in; the read gate does not.
    assert r.headers.get("X-Hub-Auth") == "sign-in"
