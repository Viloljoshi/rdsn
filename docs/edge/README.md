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

- **Outbound-only.** The edge opens no inbound ports; it polls central for results. No
  firewall holes into the secure network are required.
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
