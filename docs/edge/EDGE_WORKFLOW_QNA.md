# RadiantShield Edge — Workflow Q&A

A running question-and-answer log about how the edge node works end to end, plus the
business context for deploying it in real hospitals. New questions are appended under
**Q&A Log**; the **TL;DR** and **Glossary** stay near the top as the canonical
reference.

> **Scope:** the **edge** node (the part that runs inside the client/hospital network) —
> bulk de-identification, local PHI vault, forward to central, AI round-trip, deliver to
> local PACS.
> **Related docs:** `docs/edge/LOCAL_DEMO.md` (run it locally) ·
> `docs/edge/README.md` (install/runbook).
> **Last updated:** 2026-06-11

---

## Contents

- [TL;DR — the corrected mental model](#tldr--the-corrected-mental-model)
- [Glossary (plain English)](#glossary-plain-english)
- **Q&A Log**
  - [Q1 — Is my understanding of the two workflows correct?](#q1--is-my-understanding-of-the-two-workflows-correct-2026-06-11)
  - [Q2 — Why C-STORE for PACS ingest? I want STOW-RS.](#q2--why-c-store-for-pacs-ingest-i-want-stow-rs-2026-06-11)
  - [Q3 — How is this actually deployed and used by real hospitals?](#q3--how-is-this-actually-deployed-and-used-by-real-hospitals-2026-06-11)

---

## TL;DR — the corrected mental model

- The **Vault holds the PHI you stripped out** (real PatientName, PatientID,
AccessionNumber, StudyInstanceUID), encrypted, **locally on the edge**. It is a
secure escrow of the *original identity* — **not** a destination for anonymised
studies.
- **De-identified studies flow outward to central** (only alias UUIDs cross the
boundary). Central never receives PHI.
- The **AI result returns**, is **re-identified on the edge using the vault**, and is
**delivered to a local PACS**.
- **PACS integration is push, not fetch** — the PACS/modality pushes studies to the
edge over DICOM C-STORE; the edge does not query/pull (no C-FIND/C-MOVE in v1).
- One line: *de-identified studies go out to central; the original PHI stays locked
in the local vault so the returning AI result can be re-identified on the edge and
delivered to the local PACS. The vault is the privacy anchor, not a study
destination.*

### End-to-end flow

```
            ┌─ EDGE (client network / host) ───────────────────┐        CENTRAL (cloud)
 source ──► │ anonymise → vault PHI (local, encrypted)          │
            │                │                                  │
            │                └─ de-identified study ──POST────► │ store (alias UUIDs only)
            │                                                   │     │ route → AI vendor
            │  re-identify (using local vault) ◄── poll GET ────│ ◄───┘ AI result (de-identified)
            │                │                                  │
            │                ▼                                  │
            │            local PACS  (real identity restored)   │
            └───────────────────────────────────────────────────┘
```

Pipeline status progression:
`pending → anonymising → anonymised → forwarding → forwarded → result_pending → delivered`

### Three ways a study enters the edge


| Mode        | Command                                          | Forwards to central? | AI round-trip? | Vault                                 | Org label  |
| ----------- | ------------------------------------------------ | -------------------- | -------------- | ------------------------------------- | ---------- |
| Standalone  | `radiantshield anonymize --in <dir> --out <dir>` | No                   | No             | `~/.radiantshield/anonymize_vault.db` | `local`    |
| Bulk folder | `radiantshield ingest <folder>` (daemon)         | Yes                  | Yes            | `~/radiantshield-edge/edge_vault.db`  | `demo-org` |
| PACS push   | C-STORE SCP (`SCP_ENABLED=true`)                 | Yes                  | Yes            | `~/radiantshield-edge/edge_vault.db`  | `demo-org` |


---

## Glossary (plain English)


| Term                                  | What it really is                                                                                                                                   | Everyday analogy                            |
| ------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------- |
| **DICOM**                             | The universal file format *and* network language for medical images. Every scan is a bundle of DICOM files holding the image **plus** patient info. | "PDF + email, for medical scans"            |
| **Study**                             | One imaging exam (e.g. a patient's brain MRI) = a bundle of DICOM files.                                                                            | "One folder of photos from one appointment" |
| **PHI**                               | Protected Health Information — name, patient ID, birth date, etc. Legally protected (HIPAA/GDPR).                                                   | "The personal details on the file label"    |
| **PACS**                              | The hospital's image archive + database. Scanners send here; radiologists read from here. Speaks DICOM.                                             | "The hospital's Google Photos for scans"    |
| **Modality**                          | The scanner machine (MRI, CT, X-ray).                                                                                                               | "The camera"                                |
| **C-STORE**                           | The DICOM command for "send this study to that destination." PACS can auto-forward via C-STORE.                                                     | "Auto-upload / share"                       |
| **STOW-RS**                           | The web/HTTP (DICOMweb) way to send studies, vs the classic C-STORE network protocol.                                                               | "Upload over HTTPS instead of FTP"          |
| **Orthanc**                           | A free, open-source PACS. Used in the demo as a **stand-in** for a hospital's real PACS.                                                            | "A practice PACS for testing"               |
| **Anonymization / de-identification** | Removing PHI from DICOM files and replacing it with a random alias.                                                                                 | "Blurring out the name tag"                 |
| **Vault**                             | The encrypted **local** store holding the **original identity** so results can be restored. **Not** where anonymised studies go.                    | "A locked safe holding the real name tags"  |
| **Re-identification**                 | Putting the real patient identity back onto an AI result.                                                                                           | "Sticking the real name tag back on"        |
| **Edge node**                         | The part of this product that runs **inside the hospital** (anonymise + vault + forward + re-identify).                                             | "The privacy gateway in the basement"       |
| **Central platform**                  | The cloud part of this product that routes anonymous studies to AI vendors and returns results. Never sees PHI.                                     | "The post office in the cloud"              |
| **Alias / alias UUID**                | The random stand-in identifier that replaces PHI in the data that leaves the building.                                                              | "A reference number instead of a name"      |


---

## Q&A Log

### Q1 — Is my understanding of the two workflows correct? (2026-06-11)

**My understanding was:**

- *Option 1 (Manual Upload):* take local DICOM → upload into the anonymisation
pipeline → images anonymised → **anonymised studies sent to Vault and visible there
for verification.**
- *Option 2 (Automated PACS):* integrate with a PACS (e.g. Orthanc) → new study
triggers automatically → **study fetched from PACS** → anonymised → **anonymised
study forwarded to Vault** → verify/access from Vault.

**Answer — mostly right, with three corrections:**

1. **The Vault holds PHI, not anonymised studies.** It stores the *original* identity
  (encrypted, local) so the returning AI result can be re-identified. `vault-show`
   prints that PHI as a **proof/verification tool** — it is not "the anonymised study
   in the vault." Anonymised studies either go to an **output folder** (standalone
   `anonymize`) or are **forwarded to central** (daemon `ingest` / PACS push).
2. **PACS is push, not fetch.** The PACS/modality auto-routing **pushes** studies to
  the edge via C-STORE. The edge is a passive SCP receiver; it does not query/pull
   (no C-FIND/C-MOVE in v1).
3. **The "final destination" is not the vault.** Anonymised study → central → AI
  vendor; the re-identified **result** → local PACS. The vault only exists so
   re-identification is possible.

**Per sub-question:**

- *Is the Vault the final destination?* No — local PHI escrow only. Final
destinations: anonymised study → central/AI vendor; re-identified result → local
PACS.
- *Can PACS studies be auto-forwarded without manual intervention?* Yes —
auto-**pushed** (not fetched). With `SCP_ENABLED=true` and the hospital PACS
auto-routing pointed at the edge's AE/host/port, every new study flows through
anonymise → vault → forward → poll → re-identify → deliver with no `ingest`
command. (Studies are held ~30s after the last instance —
`SCP_IDLE_THRESHOLD_SECONDS` — before flushing, so the edge knows the study is
complete.)
- *Which is supported/working today?* **Both** — standalone `anonymize`, bulk
`ingest`, and PACS push (C-STORE SCP) all work.

**Considerations not to miss:**

- **Key custody is critical** — lose `edge_master.key` *and* its backup → every
vaulted record is permanently un-re-identifiable. Central holds no copy by design.
- **Central never holds PHI** — only alias UUIDs.
- **SCP is unencrypted (no DICOM-TLS in v1).** The AE allowlist
(`ALLOWED_CALLING_AES`) is **fail-closed defense-in-depth + audit, not
authentication** (calling AE is spoofable). The real access control is a host
firewall / source-IP ACL on the SCP port + binding the specific PACS-facing
interface (`SCP_BIND_HOST`).
- **Edge routing is limited** to surviving non-PHI tags (Modality / BodyPart). Rules
on stripped tags (ReferringPhysician, InstitutionName) won't match edge studies.
- **The AI round-trip needs routing configured on central** (a routing rule +
result-return enabled). Without it, studies stop at `forwarded` — still
anonymised/vaulted/forwarded fine, just no result returns.
- `**anonymize` ≠ `ingest`.** Standalone `anonymize` is local-only (no forward, no AI
round-trip), uses a different vault and org label (`local` vs `demo-org`) — which is
why pointing `vault-show` at the wrong vault shows the wrong data.

### Q2 — Why C-STORE for PACS ingest? I want STOW-RS. (2026-06-11)

**Answer — STOW-RS exists in this system, but only on one of the two DICOM legs.**

There are two DICOM legs, and only the delivery leg supports STOW-RS:


| Leg          | Direction                                    | Protocols supported      |
| ------------ | -------------------------------------------- | ------------------------ |
| **Ingest**   | PACS/Orthanc → **edge**                      | **C-STORE only**         |
| **Delivery** | edge → **local PACS** (re-identified result) | **C-STORE *or* STOW-RS** |


- **Inbound ingest is C-STORE-only in v1.** The edge has **no STOW-RS receiver**. The
daemon's only inbound listener is the C-STORE SCP (`scp.py`); the control plane to
central is **outbound-only** (forward loop POSTs, poll loop GETs). There is
deliberately no inbound HTTP server.
- **Outbound delivery DOES support STOW-RS** (`delivery.py` → `send_dicomweb`). That's
the real STOW-RS path in this codebase.

**Why C-STORE for ingest, not STOW-RS?** (design decision, see
`docs/plans/2026-06-10-001`):

1. **Hospital PACS auto-routing universally speaks C-STORE (DIMSE).** "Auto-forward
  every new study to this destination AE/host/port" is a C-STORE config every PACS
   and modality supports out of the box. STOW-RS auto-routing is far less common on
   the PACS side.
2. **Security posture.** The edge is outbound-only by default. A STOW-RS ingest
  endpoint means running an **inbound HTTP server** on the edge — more attack
   surface, TLS/cert/auth management — which cuts against the "edge opens no inbound
   ports except one tightly-firewalled DICOM listener" model.

**What you can do:**

- *STOW-RS for the result delivery leg (edge → Orthanc) — fully supported.* Orthanc's
DICOMweb plugin is already loaded. Restart the daemon with:
  ```bash
  export LOCAL_PACS_PROTOCOL=dicomweb
  export LOCAL_PACS_URL=http://localhost:8042/dicom-web
  # (drop LOCAL_PACS_AE / LOCAL_PACS_HOST / LOCAL_PACS_PORT — unused in dicomweb mode)
  ```
  The re-identified AI result is then delivered via STOW-RS (`POST /dicom-web/studies`)
  instead of C-STORE.
- *STOW-RS for ingest (Orthanc → edge) — not supported directly.* Workarounds:
  - **Pull via DICOMweb, then folder-ingest:** use Orthanc's WADO-RS / REST to
  download a study to a folder, then `radiantshield ingest <folder>`. Uses DICOMweb
  to *get* the files, but it's a manual pull, not automatic push.
  - **Keep C-STORE for ingest** (the working, recommended path — what real PACS
  auto-routing uses anyway).

### Q3 — How is this actually deployed and used by real hospitals? (2026-06-11)

*(Asked from the perspective of someone new to healthcare imaging — covers components,
hospital setup, where it's installed, PACS connection, end-to-end flow, packaging,
prerequisites, multi-hospital architecture, and a deployment diagram.)*

#### The problem it solves

Hospitals want to run third-party **AI** on their scans, but the scans contain patient
identity (PHI), and privacy law (HIPAA/GDPR) forbids shipping that to an outside vendor.
This product is the **privacy bridge**: it strips identity on-site *before* anything
leaves the building, sends only the anonymous version to the AI vendor, gets the result
back, and **re-attaches the real identity locally**. The AI vendor never learns who the
patient is.

#### 1. Main components

```
SCANNERS → HOSPITAL PACS → [EDGE NODE: anonymize + Vault] → CENTRAL (cloud) → AI VENDOR
                                     ↑ keeps PHI here           ↓ only anonymous data
                                RESULT comes back → re-identified → back to PACS/doctors
```

- **Hospital PACS** *(hospital already owns this)* — source of studies.
- **Edge Node** *(this product, on-prem)* — anonymize, vault PHI locally, forward
anonymous study out; later receive the AI result, re-identify, deliver back.
- **Vault** *(part of the edge)* — encrypted safe of original identities. Never leaves
the hospital.
- **Central platform** *(this product, cloud)* — routes anonymous studies to the AI
vendor and returns results. **Never sees PHI.**
- **AI vendor** *(third party)* — runs AI on anonymous images.
- **Orthanc** — *optional, demo only.* Real hospitals use their existing PACS.

#### 2. A typical hospital setup (before this product)

```
[MRI] [CT] [X-ray] ──C-STORE──► [ HOSPITAL PACS ] ◄── radiologists read studies
 (modalities)                    (central archive)
```

Scanners auto-push to the PACS; radiologists read from it. This product slots in as one
more **destination** the PACS forwards to.

#### 3. Where it's installed

- **Edge node → inside the hospital network** (mandatory — PHI must be anonymised before
it leaves). Runs on **a hospital server/VM** (recommended), **as a Docker container**,
or on a local machine (demos only).
- **Central platform → in the cloud** (run by the product vendor), shared across all
hospital customers.

#### 4. Connecting the hospital PACS

No custom code. The PACS admin adds the edge as a DICOM **C-STORE destination**
(AE title `RADIANTSHIELD` + host/IP + port, e.g. `11115`) and an **auto-routing rule**:
"on new study, also forward to RADIANTSHIELD." That's the production equivalent of the
demo's manual `curl .../modalities/edge/store`.

#### 5. End-to-end flow when a new study arrives

1. Scanner finishes a scan → sends it to the **hospital PACS**.
2. PACS auto-routing **pushes** the study to the **edge** (C-STORE).
3. Edge **waits ~30s** after the last image (to know the study is complete).
4. Edge **anonymises** every file (strips PHI → random alias).
5. Edge **vaults the original identity** (encrypted, stays on-prem).
6. Edge **forwards the anonymous study to central** (only the alias crosses the internet).
7. Central **routes to the AI vendor** → result returns.
8. Edge **polls** central, retrieves the result, **re-identifies** it via the Vault.
9. Edge **delivers the named result back** to the hospital PACS for doctors to read.

#### 6. Auto fetch / anonymise / store

- **"Fetched" → actually pushed.** The PACS pushes; the edge is a passive receiver
(matches how hospital PACS already work).
- **Anonymised** automatically on arrival; no human in the loop.
- **Stored** in two places: anonymous version → out to central; original identity → local
encrypted Vault. (The Vault holds *removed identities*, not anonymised studies.)

#### 7. Packaging for any hospital environment

- **Native install** (`curl … | bash`) using `**uv`**, which bundles its own Python 3.12
— the host's system Python is irrelevant. On Linux it auto-registers a systemd service.
- **Docker container** — prebuilt image; run it and mount a data folder.
- Hospital-specific settings live in **one config file** (`edge.env`): same code,
different config per hospital.
- The edge uses an **embedded database (SQLite)** — no separate DB server to install.

#### 8. Deployment prerequisites (edge, per hospital)

- **OS:** Linux (recommended), macOS, or Windows-via-Docker/WSL2.
- **Runtime:** `uv` (native) **or** Docker. Nothing else.
- **Database:** none to install — embedded SQLite. *(Central uses PostgreSQL, but that's
the vendor's concern, not the hospital's.)*
- **Storage:** modest — Vault + temporary staging (tens of GB is generous).
- **Network:** **outbound HTTPS** to central (edge dials out); **one inbound DICOM port**
open **only to the PACS's IP** (firewall is the real security boundary).
- **Key custody:** a safe place to back up the Vault master key (lose it → identities
unrecoverable forever).

#### 9. Recommended multi-hospital architecture

**One edge per hospital, one shared central, strict tenant isolation.**

```
  Hospital A ── Edge A ──┐
  Hospital B ── Edge B ──┤── outbound HTTPS ──► CENTRAL PLATFORM (cloud) ──► AI vendor(s)
  Hospital C ── Edge C ──┘                       (multi-tenant, per-org)
```

- Each hospital gets its **own edge** (own Vault, own master key) — identities never pool.
- Each hospital **enrolls** with central using its own org ID + short-lived secret → its
own token; central keeps tenants logically separated.
- **Central never stores PHI for anyone** — only anonymous aliases.
- Central scales independently; adding a hospital = one more lightweight edge + enrollment.

#### 10. Deployment diagram

```
┌─────────────────────── HOSPITAL NETWORK (on-prem) ───────────────────────┐
│  [MRI] [CT] [X-ray]                                                       │
│        │  C-STORE (push)                                                  │
│        ▼                                                                  │
│  ┌──────────────┐   auto-route    ┌───────────────────────────────────┐  │
│  │ HOSPITAL PACS │ ──C-STORE────►  │           EDGE NODE                │  │
│  │ (existing)    │ ◄─result────    │  • anonymize service               │  │
│  └──────────────┘                  │  • VAULT (encrypted PHI, local)    │  │
│        ▲                           │  • local DB/storage (SQLite+files) │  │
│   radiologists                     └───────────────┬───────────────────┘  │
│   (end users)                                      │ outbound HTTPS only   │
└────────────────────────────────────────────────────┼──────────────────────┘
                                                      ▼
                              ┌──────────────────────────────────────────┐
                              │      CENTRAL PLATFORM (cloud)             │
                              │  gateway · routing · PostgreSQL · storage │
                              │  (stores ONLY anonymous aliases, no PHI)  │
                              └───────────────────┬──────────────────────┘
                                                  ▼
                                          ┌───────────────┐
                                          │   AI VENDOR    │
                                          └───────────────┘
```

*(Orthanc isn't shown — in production the hospital's real PACS plays that role.)*

#### Mandatory vs optional   
**Mandatory:** hospital PACS (source) · edge node (anonymize + Vault, on-prem) · central
platform (if you want the AI round-trip) · Vault master key + backup · outbound HTTPS +
one firewalled inbound DICOM port.

**Optional:** Orthanc (demo only) · the inbound C-STORE listener (folder `ingest` is an
alternative) · the AI round-trip itself (edge alone can de-identify to a folder) ·
STOW-RS vs C-STORE for result delivery · Docker (native preferred on Linux).

#### Easiest production-ready approach

> **A small Linux VM inside the hospital network, native install via the one-line script,
> registered as a systemd service, fed by C-STORE auto-routing from the hospital's
> existing PACS.**

1. Hospital IT provisions a small Linux VM.
2. `curl -fsSL https://…/install-edge.sh | bash`.
3. Edit `edge.env` (central URL, org ID, enroll secret, result target).
4. `radiantshield enroll` → `systemctl enable --now radiantshield-edge`.
5. PACS admin adds the edge as a C-STORE destination + auto-routing rule.
6. Back up the Vault master key to the hospital's secrets manager.

Use **Docker** at step 2 if the hospital standardises on containers; **WSL2/Docker** on a
Windows host.

#### Honest caveats for any hospital

- **Inbound DICOM is unencrypted in v1 (no DICOM-TLS).** Security comes from firewalling
that port to the PACS IP. A security review may require TLS before go-live (planned
follow-up).
- **Key loss = permanent.** If the Vault master key and its backup are both lost, every
anonymised study is forever un-re-identifiable. Central holds no copy by design.

