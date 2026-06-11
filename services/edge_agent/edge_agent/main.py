"""Edge daemon: owns the vault + state DBs, runs the three pipeline loops, and
serves a localhost Unix-domain-socket control surface for the CLI.

Loops (daemon threads):
  * forward — push 'anonymised' studies to central (retry on failure)
  * poll    — pull AI results, re-identify, deliver to local PACS, ack

Ingest is triggered on demand by the CLI over the control socket (the daemon owns
the state DB exclusively — the CLI never opens it, avoiding multi-writer SQLite).

The testable cores (do_enroll, build_components, ControlHandler.handle) are kept
free of socket/thread plumbing so they can be unit-tested directly.
"""

import json
import logging
import os
import signal
import socket
import threading
from dataclasses import dataclass

import requests

from shared.logging import configure_logging

from . import keymgr, profiles
from .forward import Forwarder
from .ingest import Ingestor
from .results import ResultPoller
from .scp import EdgeStoreSCP
from .settings import EdgeSettings
from .state import EdgeState, EdgeStatus
from .vault import EdgeVault

logger = logging.getLogger(__name__)

_ENROLLMENT_FILENAME = "edge_enrollment.json"


# ── Enrollment ────────────────────────────────────────────────────────────────


def _enrollment_path(settings: EdgeSettings) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(settings.state_db_path)) or ".",
                        _ENROLLMENT_FILENAME)


def load_enrollment(settings: EdgeSettings) -> dict | None:
    path = _enrollment_path(settings)
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def do_enroll(settings: EdgeSettings, post_fn=requests.post) -> dict:
    """Enroll with central, generate + persist the local master key, store the token.

    The master key is generated locally and NEVER sent to central. Refuses to
    overwrite an existing key (overwriting orphans all vaulted PHI).
    """
    if not settings.central_url or not settings.enroll_secret:
        raise RuntimeError("central_url and enroll_secret must be configured to enroll")

    resp = post_fn(
        f"{settings.central_url.rstrip('/')}/edge/enroll",
        json={"org_id": settings.org_id, "enroll_secret": settings.enroll_secret},
        timeout=30,
    )
    resp.raise_for_status()
    body = resp.json()

    # Generate + persist the per-edge master key (only if one doesn't exist yet).
    key_path = settings.edge_key_path or os.path.join(
        os.path.dirname(os.path.abspath(settings.vault_db_path)) or ".", "edge_master.key"
    )
    if not os.path.exists(key_path):
        keymgr.save_master_key(key_path, keymgr.generate_master_key(), overwrite=False)

    enrollment = {
        "edge_id": body["edge_id"],
        "org_id": body["org_id"],
        "edge_token": body["edge_token"],
        "key_path": key_path,
    }
    with open(_enrollment_path(settings), "w") as fh:
        json.dump(enrollment, fh)
    logger.info("enrolled: edge_id=%s org=%s", body["edge_id"], body["org_id"])
    # Return without the token for safe logging by callers.
    return {"edge_id": body["edge_id"], "org_id": body["org_id"], "key_path": key_path}


# ── Component wiring ────────────────────────────────────────────────────────────


@dataclass
class Components:
    settings: EdgeSettings
    state: EdgeState
    vault: EdgeVault
    ingestor: Ingestor
    forwarder: Forwarder
    poller: ResultPoller
    scp: EdgeStoreSCP | None = None  # inbound C-STORE SCP, only when scp_enabled


def build_components(settings: EdgeSettings) -> Components:
    """Construct the daemon's components from settings + persisted enrollment."""
    enrollment = load_enrollment(settings)
    if enrollment is None:
        raise RuntimeError("edge is not enrolled — run `radiantshield enroll` first")

    master_key = keymgr.load_master_key(
        inline_b64=settings.edge_master_key, key_path=enrollment["key_path"],
    )
    org_id = enrollment["org_id"]
    edge_token = enrollment["edge_token"]

    state = EdgeState(settings.state_db_path)
    vault = EdgeVault(settings.vault_db_path, master_key)
    profile_config, base_profile = profiles.default_profile()
    ingestor = Ingestor(
        org_id=org_id, vault=vault, state=state, master_key=master_key,
        staging_dir=settings.staging_dir, profile_config=profile_config,
        base_profile=base_profile,
    )
    forwarder = Forwarder(
        state=state, staging_dir=settings.staging_dir,
        central_url=settings.central_url, edge_token=edge_token,
    )

    def _deliver(files):
        from .delivery import deliver_to_pacs
        deliver_to_pacs(files, settings)

    poller = ResultPoller(
        state=state, vault=vault, org_id=org_id, central_url=settings.central_url,
        edge_token=edge_token, deliver_fn=_deliver,
    )
    scp = None
    if settings.scp_enabled:
        scp = EdgeStoreSCP(settings=settings, ingestor=ingestor, state=state)
    return Components(settings, state, vault, ingestor, forwarder, poller, scp)


# ── Control protocol (testable, transport-free) ─────────────────────────────────


class ControlHandler:
    """Handles parsed control commands from the CLI. No socket logic here."""

    def __init__(self, components: Components):
        self._c = components

    def handle(self, cmd: dict) -> dict:
        name = cmd.get("cmd")
        if name == "ingest":
            summary = self._c.ingestor.ingest_folder(
                cmd["folder"], recursive=cmd.get("recursive", True)
            )
            return {"ok": True, "summary": summary.__dict__}
        if name == "status":
            counts = {
                s: len(self._c.state.list_by_status(s))
                for s in (
                    EdgeStatus.PENDING, EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED,
                    EdgeStatus.FORWARDING, EdgeStatus.FORWARDED, EdgeStatus.RESULT_PENDING,
                    EdgeStatus.DELIVERED, EdgeStatus.FAILED,
                )
            }
            resp = {"ok": True, "counts": counts}
            if self._c.scp is not None:
                # Surface SCP receive state + the rejected-AE / late / backpressure
                # counters so the operator can diagnose ingress (R6).
                resp["scp"] = {
                    "receiving": self._c.state.scp_pending_count(),
                    **self._c.scp.stats(),
                }
            return resp
        return {"ok": False, "error": f"unknown command {name!r}"}


# ── Socket server + loops ────────────────────────────────────────────────────────


def _serve_control(handler: ControlHandler, socket_path: str, stop: threading.Event) -> None:
    if os.path.exists(socket_path):
        os.unlink(socket_path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(socket_path)
    os.chmod(socket_path, 0o600)
    srv.listen(8)
    srv.settimeout(1.0)
    logger.info("control socket listening at %s", socket_path)
    try:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            with conn:
                data = conn.recv(65536)
                try:
                    cmd = json.loads(data.decode())
                    resp = handler.handle(cmd)
                except Exception as exc:  # noqa: BLE001 — report any handler error to the CLI
                    resp = {"ok": False, "error": str(exc)}
                conn.sendall(json.dumps(resp, default=str).encode())
    finally:
        srv.close()
        if os.path.exists(socket_path):
            os.unlink(socket_path)


def _loop(fn, interval: float, stop: threading.Event, name: str) -> None:
    while not stop.is_set():
        try:
            fn()
        except Exception:
            logger.exception("%s loop iteration failed", name)
        stop.wait(interval)


def run() -> None:
    """Daemon entry point (radiantshield-agent)."""
    settings = EdgeSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)
    components = build_components(settings)

    recovered = components.state.recover_orphans()
    if recovered:
        logger.info("recovered %d in-progress studies on startup", recovered)

    stop = threading.Event()
    handler = ControlHandler(components)
    threads = [
        threading.Thread(target=_serve_control,
                         args=(handler, settings.control_socket_path, stop), daemon=True),
        threading.Thread(target=_loop, args=(components.forwarder.forward_pending,
                         settings.poll_interval_seconds, stop, "forward"), daemon=True),
        threading.Thread(target=_loop, args=(components.poller.poll_once,
                         settings.poll_interval_seconds, stop, "poll"), daemon=True),
    ]

    # Inbound C-STORE SCP (optional): start the listener + its quiescence sweep.
    if components.scp is not None:
        components.scp.start()  # logs the unencrypted-bind warning + allowlist
        threads.append(threading.Thread(
            target=_loop, args=(components.scp.sweep,
                                settings.scp_timer_interval_seconds, stop, "scp-sweep"),
            daemon=True,
        ))

    for t in threads:
        t.start()
    # SIGTERM (systemd stop / docker stop) → clean shutdown, same as Ctrl-C.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    logger.info("edge daemon started")
    try:
        stop.wait()
    except KeyboardInterrupt:
        stop.set()
    finally:
        if components.scp is not None:
            components.scp.shutdown()
