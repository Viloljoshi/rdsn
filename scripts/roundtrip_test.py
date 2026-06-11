#!/usr/bin/env python3
"""RadiantShield full DICOM round-trip test harness ("fake Intelerad").

Drives the whole pipeline end-to-end against a running stack and verifies the
original PatientName comes back re-identified:

    send study in  ->  anonymise  ->  forward to AI vendor sim  ->  AI returns SR
    ->  re-identify  ->  C-STORE pushed back to THIS script's listener  ->  verify

This script plays the role Intelerad would: it (a) C-STOREs a study into the
platform's SCP, and (b) runs its own C-STORE SCP listener to catch the
re-identified result pushed back to it. The AI vendor simulator is NOT
re-created — it must already be running; the script just configures it as the
forward destination and watches the result come back.

Prerequisites (see scripts/README.md):
  * Stack up:        make up
  * Simulators up:   docker compose --profile pacs_simulator up -d
  * In .env:         ALLOW_INTERNAL_DESTINATIONS=true   (then restart gateway +
                     forward-engine + result-engine) — required because the AI
                     sim host and the host listener are "internal" hosts the
                     SSRF check otherwise rejects.
  * Host deps:       pip install pydicom pynetdicom requests
  * Runs on the HOST (not in a container) so the return C-STORE can reach it.

Usage:
    python scripts/roundtrip_test.py --file /path/to/study.dcm
    python scripts/roundtrip_test.py --file a.dcm --file b.dcm   # multi-file study
    python scripts/roundtrip_test.py --file s.dcm --no-return-listener --keep-config
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from typing import Any

# Heavy deps are imported lazily so `--help` works without them. main() verifies
# they're present (with a clear install hint) before doing any real work.
_MISSING: list[str] = []
try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore[assignment]
    _MISSING.append("requests")
try:
    import pydicom
    from pynetdicom import AE, AllStoragePresentationContexts, evt
    from pynetdicom.sop_class import Verification
except ImportError:  # pragma: no cover
    pydicom = None  # type: ignore[assignment]
    _MISSING.append("pydicom pynetdicom")


# ── Defaults (override via CLI) ───────────────────────────────────────────────
GATEWAY = "http://localhost:8000"
AI_SIM_HTTP = "http://localhost:3003"
SCP_HOST, SCP_PORT, SCP_AE = "localhost", 11112, "DICOM_SCP"
AI_DEST = {"ae_title": "AI_VENDOR", "host": "ai-vendor-simulator", "port": 11115}
RETURN_AE = "TEST_PACS"
RETURN_HOST_FOR_PLATFORM = "host.docker.internal"  # how Docker services reach this host
LISTEN_PORT = 11120
DEST_NAME = "roundtrip-test-ai"
RULE_NAME = "roundtrip-test-rule"

# Statuses that mean re-identification succeeded server-side.
SUCCESS_STATUSES = {"ai_completed", "ai_result_available", "ai_result_delivered"}
FAILURE_STATUSES = {"blocked", "forwarding_failed", "ai_result_failed"}


def log(msg: str) -> None:
    print(f"  {msg}", flush=True)


def step(msg: str) -> None:
    print(f"\n▶ {msg}", flush=True)


# ── Return-leg listener: a tiny C-STORE SCP that catches the re-identified study ─
class ReturnListener:
    def __init__(self, port: int, ae_title: str) -> None:
        self.port = port
        self.ae_title = ae_title
        self.received: list[Any] = []
        self._server = None

    def _on_store(self, event) -> int:
        ds = event.dataset
        ds.file_meta = event.file_meta
        self.received.append(ds)
        log(
            f"📥 listener received SOP {getattr(ds, 'SOPClassUID', '?')} "
            f"PatientName={getattr(ds, 'PatientName', '<none>')}"
        )
        return 0x0000  # Success

    def start(self) -> None:
        ae = AE(ae_title=self.ae_title)
        ae.supported_contexts = AllStoragePresentationContexts
        ae.add_supported_context(Verification)
        self._server = ae.start_server(
            ("0.0.0.0", self.port),
            block=False,
            evt_handlers=[(evt.EVT_C_STORE, self._on_store)],
        )
        log(f"listener up on 0.0.0.0:{self.port} (AE {self.ae_title})")

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()

    def matched(self, patient_name: str) -> bool:
        return any(str(getattr(d, "PatientName", "")) == patient_name for d in self.received)


# ── Gateway API client ────────────────────────────────────────────────────────
class Gateway:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token: str | None = None

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def login(self, username: str, password: str) -> None:
        r = requests.post(
            f"{self.base}/auth/token",
            data={"username": username, "password": password},
            timeout=15,
        )
        r.raise_for_status()
        self.token = r.json()["access_token"]

    def get(self, path: str, **kw) -> requests.Response:
        return requests.get(f"{self.base}{path}", headers=self._headers(), timeout=30, **kw)

    def post(self, path: str, json: dict) -> requests.Response:
        return requests.post(f"{self.base}{path}", json=json, headers=self._headers(), timeout=30)

    def delete(self, path: str) -> requests.Response:
        return requests.delete(f"{self.base}{path}", headers=self._headers(), timeout=30)


# ── Config setup (idempotent) ─────────────────────────────────────────────────
def ensure_destination(gw: Gateway) -> int:
    existing = gw.get("/destinations").json().get("destinations", [])
    for d in existing:
        if d.get("name") == DEST_NAME:
            log(f"reusing destination id={d['id']}")
            return d["id"]
    body = {
        "name": DEST_NAME,
        "protocol": "cstore",
        "ae_title": AI_DEST["ae_title"],
        "host": AI_DEST["host"],
        "port": AI_DEST["port"],
        "return_method": "dicom_cstore",
        "expected_result_format": "auto",
        "tls_required": False,
        "enabled": True,
    }
    r = gw.post("/destinations", body)
    if r.status_code == 422 and "internal" in r.text.lower():
        sys.exit(
            "✗ Destination rejected by SSRF check. Set ALLOW_INTERNAL_DESTINATIONS=true "
            "in .env and restart the gateway, then retry.\n  " + r.text
        )
    r.raise_for_status()
    dest_id = r.json()["id"]
    log(f"created destination id={dest_id} -> {AI_DEST['host']}:{AI_DEST['port']}")
    return dest_id


def pick_profile_id(gw: Gateway) -> int | None:
    profiles = gw.get("/profiles").json().get("profiles", [])
    for want in ("AI-Friendly", "Strict"):
        for p in profiles:
            if p.get("name") == want:
                log(f"using profile '{want}' id={p['id']}")
                return p["id"]
    return None  # let the platform apply its default


def ensure_rule(gw: Gateway, dest_id: int, profile_id: int | None, use_return: bool,
                assurance: bool = False) -> int:
    rules = gw.get("/routing-rules").json().get("rules", [])
    if isinstance(rules, dict):  # tolerate {"rules":[...]} vs bare list
        rules = rules.get("rules", [])
    for r in rules:
        if r.get("name") == RULE_NAME:
            gw.delete(f"/routing-rules/{r['id']}")  # recreate cleanly
            log(f"removed stale rule id={r['id']}")
    priorities = {r.get("priority") for r in rules if isinstance(r, dict)}
    priority = next(p for p in range(1, 1000) if p not in priorities)

    body: dict = {
        "name": RULE_NAME,
        "priority": priority,
        "destination_id": dest_id,
        "profile_id": profile_id,
        "conditions": [],            # catch-all
        "enabled": True,
        "assurance_enabled": assurance,
        "result_return_enabled": use_return,
    }
    if use_return:
        body["result_return_ae_override"] = {
            "ae_title": RETURN_AE,
            "host": RETURN_HOST_FOR_PLATFORM,
            "port": LISTEN_PORT,
        }
    r = gw.post("/routing-rules", body)
    if r.status_code == 422 and "internal" in r.text.lower():
        sys.exit(
            "✗ Routing rule return-override rejected by SSRF check. Set "
            "ALLOW_INTERNAL_DESTINATIONS=true in .env and restart the gateway.\n  " + r.text
        )
    r.raise_for_status()
    rule_id = r.json()["id"]
    log(f"created rule id={rule_id} priority={priority} return={'on' if use_return else 'off'} "
        f"assurance={'ON' if assurance else 'off'}")
    return rule_id


# ── Send a study in via C-STORE SCU ───────────────────────────────────────────
def send_study(paths: list[str], fresh_uids: bool = True) -> tuple[str, str]:
    """C-STORE each file to the platform SCP. Returns (PatientName, StudyInstanceUID).

    By default assigns fresh Study/Series/SOP UIDs so every run is a genuinely new
    study — the platform dedupes by StudyInstanceUID, so re-sending the same file
    would otherwise be skipped by the at-most-once guard. PatientName is preserved
    (that's what we verify on the return leg).
    """
    from pydicom.uid import generate_uid

    ae = AE()
    datasets = [pydicom.dcmread(p) for p in paths]
    patient_name = str(getattr(datasets[0], "PatientName", ""))

    if fresh_uids:
        new_study, new_series = generate_uid(), generate_uid()
        for ds in datasets:
            ds.StudyInstanceUID = new_study
            ds.SeriesInstanceUID = new_series
            new_sop = generate_uid()
            ds.SOPInstanceUID = new_sop
            ds.file_meta.MediaStorageSOPInstanceUID = new_sop
    study_uid = str(getattr(datasets[0], "StudyInstanceUID", ""))
    log(f"PatientName={patient_name!r}  StudyInstanceUID={study_uid}"
        f"{'  (fresh UIDs)' if fresh_uids else ''}")

    for ds in datasets:
        ae.add_requested_context(ds.SOPClassUID, ds.file_meta.TransferSyntaxUID)

    assoc = ae.associate(SCP_HOST, SCP_PORT, ae_title=SCP_AE)
    if not assoc.is_established:
        sys.exit(f"✗ Could not associate with SCP {SCP_AE}@{SCP_HOST}:{SCP_PORT} — is the stack up?")
    try:
        for ds in datasets:
            status = assoc.send_c_store(ds)
            if status is None or status.Status != 0x0000:
                sys.exit(f"✗ C-STORE failed: status={status}")
        log(f"sent {len(datasets)} file(s) via C-STORE to {SCP_AE}@{SCP_HOST}:{SCP_PORT}")
    finally:
        assoc.release()
    return patient_name, study_uid


# ── Poll the study through the pipeline ───────────────────────────────────────
def latest_created(gw: Gateway) -> str:
    """Newest created_at among existing studies (snapshot taken before sending)."""
    studies = gw.get("/studies").json().get("studies", [])
    return max((s.get("created_at") or "" for s in studies), default="")


def track_study(gw: Gateway, after: str, listener: ReturnListener | None,
                patient_name: str, timeout: float) -> tuple[str, str | None, str | None]:
    """Find the new study (created_at > `after`) and follow it to completion.

    The alias_id is NULL until anonymisation finishes, so we identify the study by
    its stable created_at and read status (and the alias, once assigned) from the
    studies list. Returns (outcome, alias, last_status).
    """
    deadline = time.time() + timeout
    my_created: str | None = None
    alias: str | None = None
    last: str | None = None
    while time.time() < deadline:
        studies = gw.get("/studies").json().get("studies", [])
        if my_created is None:
            newer = [s for s in studies if (s.get("created_at") or "") > after]
            if newer:
                newer.sort(key=lambda s: s["created_at"], reverse=True)
                my_created = newer[0]["created_at"]
            else:
                time.sleep(1)
                continue
        mine = next((s for s in studies if s.get("created_at") == my_created), None)
        if mine:
            status = mine.get("status")
            if mine.get("alias_id") and alias is None:
                alias = mine["alias_id"]
                log(f"alias_id: {alias}")
            if status != last:
                log(f"status: {status}")
                last = status
            if listener and listener.matched(patient_name):
                return "RETURNED", alias, status
            if status in FAILURE_STATUSES:
                return f"FAILED:{status}", alias, status
            if status in SUCCESS_STATUSES and listener is None:
                return "REIDENTIFIED", alias, status
        time.sleep(2)
    return f"TIMEOUT:{last}", alias, last


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description="RadiantShield full round-trip test harness")
    ap.add_argument("--file", action="append", required=True, dest="files",
                    help="Path to a .dcm file (repeat for a multi-file study)")
    ap.add_argument("--gateway", default=GATEWAY)
    ap.add_argument("--username", default="admin")
    ap.add_argument("--password", default="admin")
    ap.add_argument("--ai-timeout", type=float, default=120.0,
                    help="Seconds to wait for the full round-trip (default 120)")
    ap.add_argument("--no-return-listener", action="store_true",
                    help="Skip the return-leg listener; verify only that re-id completes")
    ap.add_argument("--keep-config", action="store_true",
                    help="Do not delete the test destination/rule afterwards")
    ap.add_argument("--reuse-uids", action="store_true",
                    help="Send the file's original UIDs (default: assign fresh UIDs so "
                         "each run is a new study and isn't deduped)")
    ap.add_argument("--assurance", action="store_true",
                    help="Enable the PHI assurance gate on the routing rule (re-scans the "
                         "anonymised study before forwarding; blocks if real PHI remains)")
    args = ap.parse_args()

    if _MISSING:
        sys.exit("Missing dependencies — install with:\n  pip install " + " ".join(_MISSING))

    use_return = not args.no_return_listener
    gw = Gateway(args.gateway)
    listener: ReturnListener | None = None
    rule_id = dest_id = None

    print("=" * 64)
    print("RadiantShield — full DICOM round-trip test")
    print("=" * 64)

    # 1. Prechecks
    step("Prechecks")
    try:
        gw.get("/health/live").raise_for_status()
        log("gateway: up")
    except Exception as e:
        sys.exit(f"✗ Gateway not reachable at {args.gateway} — run `make up`. ({e})")
    try:
        requests.get(AI_SIM_HTTP, timeout=10)
        log("ai-vendor-simulator: up")
    except Exception:
        sys.exit("✗ AI vendor simulator not reachable at " + AI_SIM_HTTP +
                 " — run `docker compose --profile pacs_simulator up -d`.")

    # 2. Login
    step("Login")
    gw.login(args.username, args.password)
    log(f"logged in as {args.username}")

    try:
        # 3. Listener (the "fake Intelerad" return receiver)
        if use_return:
            step("Start return listener")
            listener = ReturnListener(LISTEN_PORT, RETURN_AE)
            listener.start()

        # 4. Configure destination + routing rule
        step("Configure destination + routing rule")
        dest_id = ensure_destination(gw)
        profile_id = pick_profile_id(gw)
        rule_id = ensure_rule(gw, dest_id, profile_id, use_return, assurance=args.assurance)

        # 5. Snapshot existing studies, then send
        before = latest_created(gw)
        step("Send study into the platform (C-STORE)")
        patient_name, _study_uid = send_study(args.files, fresh_uids=not args.reuse_uids)

        # 6. Track our study through the pipeline (waits for the alias to appear)
        step("Track the study through the pipeline")
        outcome, _alias, final = track_study(gw, before, listener, patient_name, args.ai_timeout)

        # 7. Report
        step("Result")
        ok = False
        if outcome == "RETURNED":
            ok = True
            print(f"\n✅ FULL CIRCLE: re-identified study returned to the listener with "
                  f"PatientName={patient_name!r} — the round-trip works end to end.")
        elif outcome == "REIDENTIFIED":
            ok = True
            print("\n✅ Re-identification completed (status reached a success state). "
                  "Return-leg listener was disabled (--no-return-listener).")
        elif outcome.startswith("TIMEOUT"):
            # Re-id may have completed server-side even if the push-back didn't reach us.
            if final in SUCCESS_STATUSES:
                print(f"\n⚠️  PARTIAL: re-identification succeeded server-side (status={final}), "
                      f"but the result did not reach the listener within {args.ai_timeout:.0f}s.\n"
                      f"   Likely the Docker→host return leg (host.docker.internal / "
                      f"ALLOW_INTERNAL_DESTINATIONS / firewall). The core pipeline works.")
            else:
                print(f"\n✗ TIMEOUT: study stuck at status={final} after {args.ai_timeout:.0f}s. "
                      f"Check `make logs service=forward-engine` / `result-engine`.")
        elif outcome.startswith("FAILED"):
            print(f"\n✗ FAILED: study reached failure status '{outcome.split(':', 1)[1]}'. "
                  f"Check forward-engine / result-engine logs.")
        return 0 if ok else 1

    finally:
        if listener:
            listener.stop()
        # Best-effort cleanup AFTER the round-trip (never mid-flight). matched_rule_id
        # is ON DELETE SET NULL, so deleting a rule a completed study referenced is safe.
        if not args.keep_config:
            step("Cleanup")
            for label, path in (("routing rule", f"/routing-rules/{rule_id}" if rule_id else None),
                                ("destination", f"/destinations/{dest_id}" if dest_id else None)):
                if path:
                    try:
                        gw.delete(path)
                        log(f"deleted test {label}")
                    except Exception as e:  # noqa: BLE001
                        log(f"could not delete test {label} ({e}) — ignoring")
        else:
            log("--keep-config set: leaving test destination/rule in place")


if __name__ == "__main__":
    sys.exit(main())
