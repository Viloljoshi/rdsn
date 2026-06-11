"""provision: doctor tri-state logic + destination/rule body construction."""

from radiantshield_cli import auth, provision
from radiantshield_cli.config import load_config


class FakeClient:
    """Stands in for GatewayClient. Per-test knobs via class attributes."""

    health_ok = True
    destinations: list = []
    rules: list = []
    created_body: dict | None = None

    def __init__(self, cfg):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def health(self):
        return FakeClient.health_ok

    def close(self):
        pass

    def list_destinations(self):
        return FakeClient.destinations

    def create_destination(self, body):
        FakeClient.created_body = body
        return {"id": 7, **body}

    def list_routing_rules(self):
        return FakeClient.rules

    def create_routing_rule(self, body):
        FakeClient.created_body = body
        return {"id": 9, **body}


def _patch(monkeypatch, *, login=None, echo=(True, "ok"), health=True, reachable=False):
    FakeClient.health_ok = health
    monkeypatch.setattr(provision, "GatewayClient", FakeClient)
    monkeypatch.setattr(provision.dicom_send, "c_echo", lambda **kw: echo)
    monkeypatch.setattr(provision.dicom_send, "tcp_reachable", lambda *a, **k: reachable)
    if login is not None:
        monkeypatch.setattr(provision.auth, "login", login)


# ── Check.ok convenience ──────────────────────────────────────────────────────

def test_check_ok_property():
    assert provision.Check("x", "ok", "").ok is True
    assert provision.Check("x", "warn", "").ok is True   # warn is not a failure
    assert provision.Check("x", "fail", "").ok is False


# ── doctor ────────────────────────────────────────────────────────────────────

def _status(checks, name):
    return next((c.status for c in checks if c.name == name), None)


def test_doctor_all_ok(monkeypatch, rs_home):
    _patch(monkeypatch, login=lambda cfg, interactive=False: "tok", echo=(True, "pong"))
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "10.0.0.5", 11113, "HOROS"
    checks = provision.doctor(cfg)
    assert _status(checks, "gateway health") == "ok"
    assert _status(checks, "authentication") == "ok"
    assert _status(checks, "hospital PACS") == "ok"
    # The edge uploads to the platform over HTTPS — there is no platform DICOM check.
    assert all(c.name != "C-ECHO platform SCP" for c in checks)


def test_doctor_warns_when_no_password(monkeypatch, rs_home):
    def no_pw(cfg, interactive=False):
        raise auth.MissingCredentialsError("no password")

    _patch(monkeypatch, login=no_pw)
    cfg = load_config()  # no PACS configured
    checks = provision.doctor(cfg)
    assert _status(checks, "authentication") == "warn"     # setup gap, not failure
    assert _status(checks, "hospital PACS") == "warn"  # not configured
    # warns must not be hard failures
    assert all(c.ok for c in checks if c.status == "warn")


def test_doctor_fails_on_bad_credentials(monkeypatch, rs_home):
    def bad(cfg, interactive=False):
        raise auth.AuthError("Login failed (401)")

    _patch(monkeypatch, login=bad)
    checks = provision.doctor(load_config())
    assert _status(checks, "authentication") == "fail"


def test_doctor_fails_on_pacs_unreachable(monkeypatch, rs_home):
    # c_echo fails AND tcp probe fails → genuinely unreachable → fail
    _patch(monkeypatch, login=lambda cfg, interactive=False: "tok",
           echo=(False, "no route"), reachable=False)
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "10.0.0.5", 11113, "HOROS"
    checks = provision.doctor(cfg)
    assert _status(checks, "hospital PACS") == "fail"


def test_doctor_ai_ok_when_cecho_unsupported_but_reachable(monkeypatch, rs_home):
    # Storage SCPs reject C-ECHO but accept C-STORE: c_echo fails, TCP connects
    # → reachable → ok (not a false 'fail').
    _patch(monkeypatch, login=lambda cfg, interactive=False: "tok",
           echo=(False, "no assoc"), reachable=True)
    cfg = load_config()
    cfg.ai_transport, cfg.ai_dest_host, cfg.ai_dest_port, cfg.ai_dest_ae = (
        "cstore", "10.0.0.9", 11115, "AI_VENDOR",
    )
    checks = provision.doctor(cfg)
    assert _status(checks, "AI destination") == "ok"


def _detail(checks, name):
    return next((c.detail for c in checks if c.name == name), "")


def test_doctor_warns_when_pacs_points_at_simulator(monkeypatch, rs_home):
    # localhost:11113 = the bundled PACS simulator → reachable but wrong target → warn.
    _patch(monkeypatch, login=lambda c, interactive=False: "tok", echo=(False, "x"), reachable=True)
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "localhost", 11113, "HOROS"
    checks = provision.doctor(cfg)
    assert _status(checks, "hospital PACS") == "warn"
    assert "simulator" in _detail(checks, "hospital PACS").lower()


def test_doctor_warns_on_pacs_self_loop(monkeypatch, rs_home):
    # PACS pointed at this edge's own listener → loop → warn.
    _patch(monkeypatch, login=lambda c, interactive=False: "tok", echo=(False, "x"), reachable=True)
    cfg = load_config()
    cfg.edge_listen_port = 11119
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "localhost", 11119, "HOROS"
    checks = provision.doctor(cfg)
    assert _status(checks, "hospital PACS") == "warn"
    assert "loop" in _detail(checks, "hospital PACS").lower()


def test_doctor_real_pacs_port_no_warning(monkeypatch, rs_home):
    # localhost:11114 (Horos) is not a known sim/internal port → plain ok.
    _patch(monkeypatch, login=lambda c, interactive=False: "tok", echo=(False, "x"), reachable=True)
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "localhost", 11114, "HOROS"
    checks = provision.doctor(cfg)
    assert _status(checks, "hospital PACS") == "ok"


def test_doctor_ai_sim_port_ok_but_annotated(monkeypatch, rs_home):
    # The AI sim on localhost:11115 is the expected dev target → ok, with a note.
    _patch(monkeypatch, login=lambda c, interactive=False: "tok", echo=(False, "x"), reachable=True)
    cfg = load_config()
    cfg.ai_transport, cfg.ai_dest_host, cfg.ai_dest_port, cfg.ai_dest_ae = (
        "cstore", "localhost", 11115, "AI_VENDOR",
    )
    checks = provision.doctor(cfg)
    assert _status(checks, "AI destination") == "ok"
    assert "simulator" in _detail(checks, "AI destination").lower()


def test_doctor_auth_ok_with_valid_cached_token(monkeypatch, rs_home):
    # A valid cached edge token authenticates without any password/login.
    import base64
    import json
    import time
    from radiantshield_cli.config import load_config as _lc
    cfg0 = _lc()
    cfg0.home.mkdir(parents=True, exist_ok=True)
    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": int(time.time()) + 99999}).encode()
    ).decode().rstrip("=")
    cfg0.token_path.write_text(f"x.{payload}.y", encoding="utf-8")

    def boom(cfg, interactive=False):  # login must NOT be called
        raise AssertionError("login should not be called when a valid token exists")

    _patch(monkeypatch, login=boom)
    checks = provision.doctor(load_config())
    assert _status(checks, "authentication") == "ok"


def test_doctor_fails_on_gateway_down(monkeypatch, rs_home):
    _patch(monkeypatch, login=lambda cfg, interactive=False: "tok", health=False)
    checks = provision.doctor(load_config())
    assert _status(checks, "gateway health") == "fail"


# ── provisioning bodies ───────────────────────────────────────────────────────

def test_create_cstore_destination_body(monkeypatch, rs_home):
    _patch(monkeypatch)
    dest = provision.create_cstore_destination(
        load_config(), name="vendorA", ae_title="AI_VENDOR", host="ai.example.com", port=11115
    )
    body = FakeClient.created_body
    assert dest["id"] == 7
    assert body["protocol"] == "cstore"
    assert body["ae_title"] == "AI_VENDOR" and body["port"] == 11115
    assert body["enabled"] is True


def test_create_routing_rule_picks_free_priority_and_sets_override(monkeypatch, rs_home):
    FakeClient.rules = [{"priority": 1}, {"priority": 2}]
    _patch(monkeypatch)
    provision.create_routing_rule(
        load_config(), name="catch-all", destination_id=7,
        result_return={"ae_title": "RS_EDGE", "host": "10.0.0.9", "port": 11119},
    )
    body = FakeClient.created_body
    assert body["priority"] == 3                      # first free priority
    assert body["result_return_enabled"] is True
    assert body["result_return_ae_override"]["ae_title"] == "RS_EDGE"


def test_create_routing_rule_without_override(monkeypatch, rs_home):
    FakeClient.rules = []
    _patch(monkeypatch)
    provision.create_routing_rule(load_config(), name="r", destination_id=1)
    body = FakeClient.created_body
    assert body["priority"] == 1
    assert body["result_return_enabled"] is False
    assert "result_return_ae_override" not in body
