# RadiantShield Edge Node — Install & Runbook

The **edge node** runs inside a client's secure network. It bulk-ingests DICOM from a
folder, **anonymises and vaults PHI locally**, forwards only **de-identified** studies
to the central platform, and **polls** (outbound-only) for AI results which it
**re-identifies locally** and delivers to a local PACS. Central never receives PHI —
the only identifiers that cross the boundary are the alias UUID and alias study UID.

This is a separate, automatable surface from the 3002 PACS Simulator GUI.

---

## What gets installed

| Component | Role |
|---|---|
| `radiantshield-agent` (daemon) | Owns the local vault + state SQLite DBs; runs the forward + poll loops; serves a localhost Unix control socket. Makes **only outbound** connections. |
| `radiantshield` (CLI) | Thin client over the control socket: `enroll`, `ingest`, `status`. |
| Local **vault** (`edge_vault.db`) | AES-256-GCM encrypted PHI, per-record HKDF keys, under a master key that **never leaves the host**. |
| Local **state** (`edge_state.db`) | Durable, resumable, crash-safe job state (separate file from the vault). |

---

## Install (native — primary)

```bash
curl -fsSL https://<your-host>/install-edge.sh | bash
```

The installer (`scripts/install-edge.sh`) verifies prerequisites (`uv`), installs the
package, writes a config template at `/var/lib/radiantshield-edge/edge.env` (only if
absent — it is **never** clobbered), and registers a hardened `systemd` service. It
**never regenerates an existing vault master key** (doing so would orphan all vaulted
PHI).

> **Docker alternative.** A container image is provided (`services/edge_agent/Dockerfile`).
> Bind-mount a persistent volume at `/data` (vault + key + state) and the ingest folder
> read-only. Native install is preferred because many clinical hosts cannot run Docker
> and because the vault key custody is simpler on a known host path.

## Configure → enroll → run

1. Edit `/var/lib/radiantshield-edge/edge.env`: set `CENTRAL_URL`, `ORG_ID`,
   `ENROLL_SECRET` (issued by your central admin, short-lived/rotated), and the
   `LOCAL_PACS_*` delivery target.
2. Enroll (generates the local master key, never sent to central):
   ```bash
   radiantshield enroll
   ```
3. Start the daemon:
   ```bash
   systemctl enable --now radiantshield-edge
   ```
4. Bulk-ingest a folder:
   ```bash
   radiantshield ingest /data/studies --recursive
   radiantshield status
   ```

---

## PACS push ingest (C-STORE SCP receiver)

When the admin has **no local DICOM files** because everything lives on a hospital PACS,
enable the edge's inbound **DICOM C-STORE SCP**. The hospital points its PACS/modality
auto-routing at the edge's AE + host + port; new studies then arrive **automatically** as
modalities produce them and flow through the **same** pipeline (anonymise → vault →
forward → poll → re-identify → deliver). Folder `ingest` still works alongside it.

### Enable it (`edge.env`)

```dotenv
SCP_ENABLED=true
SCP_AE_TITLE=RADIANTSHIELD            # what the PACS targets (≤16 ASCII chars)
SCP_BIND_HOST=10.0.0.5                # REQUIRED — the interface facing the PACS (NO 0.0.0.0 default)
SCP_PORT=11115                        # pick a free port (the local demo's AI-vendor sim also uses 11115)
ALLOWED_CALLING_AES=HOSPITAL_PACS,CT_SCANNER   # comma-separated; empty ⇒ rejects everything (fail-closed)
# Optional tuning (sane defaults shown):
# SCP_IDLE_THRESHOLD_SECONDS=30       # a study is processed this long after its last instance
# SCP_MAX_PENDING_STUDIES=100         # backpressure ceiling
# SCP_MAX_FILE_MB=100                 # per-instance encoded cap
```

Then restart the daemon (`systemctl restart radiantshield-edge`) and:

```bash
radiantshield status          # shows an "scp" block: receiving / rejections / late_after_flush
```

### ⚠️ Security — the network ACL is the real boundary

The calling AE title is **cleartext and spoofable**, and C-ECHO is answered for **any**
caller (so PACS admins can test connectivity). The allowlist is **fail-closed
defense-in-depth + audit, not authentication**. You **must**:

1. **Bind to the specific interface** facing the PACS (`SCP_BIND_HOST`) — the daemon
   refuses to start the SCP without it.
2. **Add a host firewall / source-IP ACL** restricting `SCP_PORT` to the known PACS
   IP(s). This is the actual access control.
3. Accept that **v1 has no DICOM-TLS** — inbound DICOM is **unencrypted** (the daemon logs
   this loudly at startup). A hospital security review may require TLS before production;
   encrypted inbound is a planned follow-up.

### Verify connectivity

From the PACS host (or any allowed AE), a C-ECHO should succeed and an out-of-allowlist
C-STORE should be refused + logged. Locally you can test with `storescu` or the
pacs_simulator. The hospital adds the edge as a **C-STORE destination** (AE + host + port)
in its routing — this typically needs a PACS administrator.

> **In-transit PHI note.** Received instances are written **un-anonymised** to the SCP
> incoming dir (`SCP_INCOMING_DIR`, under the edge data dir) until the study is claimed and
> staged, then purged. Keep that dir on protected storage; it is the only place raw PHI
> touches disk before anonymisation.

---

## Data flow

```
Client secure network                          Central platform
folder ─► edge: anonymise ─► vault PHI (local)
                 │ de-identified study (alias UIDs only)
                 ▼ POST /edge/studies (outbound)
                                              route → AI vendor → result
                 ◄── poll GET /edge/results ──┘ (outbound; no inbound to the network)
        edge: re-identify (local vault) ─► local PACS
```

---

## Operational notes

- **Outbound-only by default.** With folder ingest the edge opens no inbound ports; it
  polls central for results. **Exception:** enabling the C-STORE SCP (`SCP_ENABLED=true`)
  opens one inbound DICOM listener — see *PACS push ingest* above for its mandatory
  interface-bind + source-IP ACL and the no-TLS caveat. The control plane to central stays
  outbound-only regardless.
- **Key custody (critical).** The vault master key lives at `EDGE_KEY_PATH` (0600).
  Back it up to your **own** secrets manager — **separately** from the vault DB.
  > ⚠️ If the master key **and** its backup are both lost, every vaulted record becomes
  > **permanently un-re-identifiable**. Central holds no copy by design. `radiantshield
  > enroll` can emit a passphrase-wrapped key export for safe client-side backup.
- **No PHI on the wire.** Forwarding runs a **mandatory strict PHI gate**; a study with
  residual PHI is failed, never forwarded. The real `StudyInstanceUID` lives only in the
  local vault. You can verify with a packet capture: only alias UIDs cross to central.
- **Resumable bulk runs.** State transitions are crash-safe (compare-and-swap); an
  interrupted run resumes without reprocessing completed studies or losing any. Re-running
  `ingest` over the same folder is idempotent (aliases are reused, not regenerated).
- **Routing limitation (v1).** Central routes edge studies on surviving non-PHI tags
  (Modality / BodyPart). Rules on stripped tags (ReferringPhysicianName, InstitutionName)
  do not apply to edge studies.
- **Upgrades.** Re-running the installer upgrades the code; back up the vault DB first.
  The config and master key are preserved.
```
