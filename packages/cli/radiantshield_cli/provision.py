"""Light provisioning + connectivity checks (plan §4, kept minimal).

``doctor`` runs the connectivity matrix surfaced by ``rs doctor``. The
destination/rule/profile helpers are thin wrappers over the gateway API used by
the ``rs provision ...`` subcommands — enough to stand the pipeline up from the
edge without reaching for the dashboard, without becoming a full admin console.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass

from . import auth, dicom_send
from .api import ApiError, GatewayClient
from .config import Config


Status = str  # "ok" | "warn" | "fail"


@dataclass(slots=True)
class Check:
    name: str
    status: Status
    detail: str

    @property
    def ok(self) -> bool:
        """Back-compat convenience: True unless this is a hard failure."""
        return self.status != "fail"


def _b(ok: bool) -> Status:
    return "ok" if ok else "fail"


def _token_expired(token: str) -> bool:
    """Best-effort JWT expiry check (no signature verification — just reads ``exp``)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        exp = data.get("exp")
        return exp is not None and float(exp) < time.time()
    except Exception:  # noqa: BLE001 — unparseable token: don't claim expired
        return False


# Known RadiantShield-internal / bundled-simulator DICOM ports. Pointing a real
# destination at one of these on localhost is almost always a misconfiguration —
# reachability alone can't catch it (storage SCPs don't echo their AE).
_KNOWN_LOCAL_PORTS = {
    11112: "the platform DICOM SCP",
    11113: "the bundled PACS simulator",
    11115: "the bundled AI vendor simulator",
}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _reachability_check(
    name: str,
    host: str,
    port: int,
    ae_title: str,
    calling_ae: str,
    *,
    role: str,
    edge_listen_port: int | None = None,
) -> "Check":
    """C-ECHO probe with a TCP fallback + an identity sanity-check.

    Storage-only SCPs (AI vendors, some PACS) accept C-STORE but reject C-ECHO,
    so a failed ping does NOT mean unreachable — a TCP connect still counts.

    Reachability only proves *something* answers on host:port — not that it's the
    PACS/AI you intended. So we also flag a likely mismatch: a localhost
    destination pointed at this edge's own listener (a loop), or at a known
    simulator/internal port (e.g. a hospital-PACS pointed at the bundled sim).
    """
    ok, detail = dicom_send.c_echo(host=host, port=port, called_ae=ae_title, calling_ae=calling_ae)
    reachable = ok or dicom_send.tcp_reachable(host, port)
    if not reachable:
        return Check(name, "fail", f"{ae_title}@{host}:{port} unreachable")

    base = detail if ok else (
        f"{ae_title}@{host}:{port} reachable (C-ECHO unsupported — normal for storage SCPs)"
    )
    local = host in _LOCAL_HOSTS

    # Self-loop: a destination pointing back at this edge's own SCP.
    if local and edge_listen_port is not None and port == edge_listen_port:
        return Check(name, "warn",
                     f"reachable, but :{port} is THIS edge's own listener — that's a loop. "
                     f"Point {name} at the real target.")

    known = _KNOWN_LOCAL_PORTS.get(port) if local else None
    if known:
        if role == "pacs":
            # Return-to-PACS aimed at a sim/internal port → results won't reach a real PACS.
            return Check(name, "warn",
                         f"reachable, but :{port} is {known}, not a real PACS — re-identified "
                         f"results won't reach the hospital PACS/Horos. Check the port.")
        # AI destination: the bundled AI sim (11115) IS the expected dev target — just annotate.
        return Check(name, "ok", f"{base}  ·  {known}")

    return Check(name, "ok", base)


def doctor(cfg: Config) -> list[Check]:
    """Run the full connectivity matrix. Never raises — each probe is isolated.

    Each check is ``ok`` / ``warn`` / ``fail``. ``warn`` means "not set up yet"
    (e.g. no password, no PACS configured) — a gap to address, not a broken
    connection. Only ``fail`` represents something actually wrong.
    """
    checks: list[Check] = []

    # 1. Gateway health
    client = GatewayClient(cfg)
    try:
        ok = client.health()
        checks.append(Check("gateway health", _b(ok), f"{cfg.gateway_url}/health/live"))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("gateway health", "fail", str(exc)))

    # 2. Auth — a valid cached edge token IS authentication (the package bakes a
    #    long-lived edge token, so no password is expected on a normal edge box).
    cached = auth.load_cached_token(cfg)
    if cached and not _token_expired(cached):
        checks.append(Check("authentication", "ok", "edge token present (valid)"))
    elif cached:
        checks.append(Check("authentication", "warn", "edge token expired — re-issue the package or `rshield login`"))
    else:
        try:
            token = auth.login(cfg, interactive=False)
            checks.append(Check("authentication", _b(bool(token)), f"user {cfg.username!r}"))
        except auth.MissingCredentialsError:
            checks.append(Check("authentication", "warn", "no edge token or password — run `rshield login`"))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("authentication", "fail", str(exc)))

    # 3. C-ECHO hospital PACS (return-to-PACS target) — only if configured.
    #    (The edge uploads anonymised studies to the platform over HTTPS, so there
    #    is no DICOM check against the platform — only against the local PACS.)
    if cfg.pacs_host and cfg.pacs_port and cfg.pacs_ae:
        checks.append(_reachability_check(
            "hospital PACS", cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae, cfg.edge_ae,
            role="pacs", edge_listen_port=cfg.edge_listen_port,
        ))
    else:
        checks.append(Check("hospital PACS", "warn", "not configured (needed for return-to-PACS)"))

    # 4. AI destination — only when forwarding to AI via C-STORE. Storage SCPs
    #    reject C-ECHO, so this uses the TCP-fallback reachability check.
    if cfg.ai_transport == "cstore" and cfg.ai_dest_host and cfg.ai_dest_port and cfg.ai_dest_ae:
        checks.append(_reachability_check(
            "AI destination", cfg.ai_dest_host, cfg.ai_dest_port, cfg.ai_dest_ae, cfg.edge_ae,
            role="ai", edge_listen_port=cfg.edge_listen_port,
        ))

    client.close()
    return checks


# ── destinations ─────────────────────────────────────────────────────────────

def create_cstore_destination(
    cfg: Config, *, name: str, ae_title: str, host: str, port: int,
    return_method: str = "dicom_cstore", tls_required: bool = False,
) -> dict:
    body = {
        "name": name,
        "protocol": "cstore",
        "ae_title": ae_title,
        "host": host,
        "port": port,
        "return_method": return_method,
        "expected_result_format": "auto",
        "tls_required": tls_required,
        "enabled": True,
    }
    with GatewayClient(cfg) as client:
        return client.create_destination(body)


def list_destinations(cfg: Config) -> list[dict]:
    with GatewayClient(cfg) as client:
        return client.list_destinations()


def delete_destination(cfg: Config, dest_id: int) -> None:
    with GatewayClient(cfg) as client:
        client.delete_destination(dest_id)


# ── routing rules ─────────────────────────────────────────────────────────────

def create_routing_rule(
    cfg: Config, *, name: str, destination_id: int, profile_id: int | None = None,
    result_return: dict | None = None, assurance: bool = False,
) -> dict:
    with GatewayClient(cfg) as client:
        rules = client.list_routing_rules()
        priorities = {r.get("priority") for r in rules if isinstance(r, dict)}
        priority = next(p for p in range(1, 10000) if p not in priorities)
        body: dict = {
            "name": name,
            "priority": priority,
            "destination_id": destination_id,
            "profile_id": profile_id,
            "conditions": [],
            "enabled": True,
            "assurance_enabled": assurance,
            "result_return_enabled": result_return is not None,
        }
        if result_return is not None:
            body["result_return_ae_override"] = result_return
        return client.create_routing_rule(body)


def list_routing_rules(cfg: Config) -> list[dict]:
    with GatewayClient(cfg) as client:
        return client.list_routing_rules()


def delete_routing_rule(cfg: Config, rule_id: int) -> None:
    with GatewayClient(cfg) as client:
        client.delete_routing_rule(rule_id)


def list_profiles(cfg: Config) -> list[dict]:
    with GatewayClient(cfg) as client:
        return client.list_profiles()


__all__ = [
    "ApiError",
    "Check",
    "create_cstore_destination",
    "create_routing_rule",
    "delete_destination",
    "delete_routing_rule",
    "doctor",
    "list_destinations",
    "list_profiles",
    "list_routing_rules",
]
