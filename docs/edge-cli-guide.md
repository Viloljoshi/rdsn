# RadiantShield Edge CLI (`rshield`) — User Guide

A hands-on guide to the RadiantShield **edge proxy** — the `rshield` tool that runs
on a hospital machine, **anonymises DICOM locally**, keeps the PHI vault locally,
and uploads only anonymised data to the platform. If you just want a command
cheat-sheet, see [`packages/cli/README.md`](../packages/cli/README.md).

> **Architecture note.** This tool implements the edge-anonymisation model (see
> [ADR 0001](adr/0001-edge-anonymisation.md)): anonymisation, the PHI↔alias ledger,
> and re-identification all run **at the edge**. The platform is a **status
> dashboard + package builder** and never sees PHI.

---

## 1. What "edge" means, and what this tool does

**"Edge" = the hospital's on-premises machine**, at the boundary (edge) of their
network — inside the firewall, between the local PACS and the outside world. The
idea is to do the PHI-sensitive work *where the data lives* so raw patient data
never leaves the building.

```text
   HOSPITAL NETWORK  ("the edge")          │ firewall │      OUTSIDE
 ┌────────────────────────────────────┐    │          │
 │ PACS ──► rshield (edge proxy)        │    │          │
 │          • anonymise (PS3.15)        │ ───┼──────────┼──► platform DASHBOARD
 │          • local PHI ledger (AES)    │  anonymised + status (no PHI)
 │          • re-identify results       │    │          │
 │   ▲                    │             │ ───┼──────────┼──► AI vendor (anonymised)
 │   └── return to PACS ◄─┘ re-identified│    │          │
 └────────────────────────────────────┘    │          │
        RAW PHI NEVER LEAVES THIS BOX  ──────┘
```

`rshield` does four things, all on the edge box:

1. **Receive** DICOM — live from the PACS (`rshield agent start`) or in bulk from disk
   (`rshield import`).
2. **Anonymise locally** (PS3.15 + your profiles) and **store the original PHI in a
   local encrypted ledger** (SQLite + AES-256-GCM; key generated on this box).
3. **Upload** only the anonymised study + a status event to the platform dashboard.
4. **(Optional, Phase 2)** forward the anonymised study to an AI vendor, then
   **re-identify** the returned result *locally* and C-STORE it back to the PACS.

It talks to the platform **only over HTTPS** (auth + upload + status). It never
sends raw DICOM anywhere.

---

## 2. Getting `rshield` onto the edge box

There are two ways: a **pre-configured package** from the dashboard (recommended
for hospitals), or a **manual install** (dev / power users).

### Option A — the dashboard's Edge Package (recommended)

A platform admin opens **Dashboard → Edge Package**, fills the form (site name,
hospital PACS, anonymisation profiles, optional AI destination), and downloads a
zip pre-configured for that hospital. The zip contains:

| File | Goes to | What it is |
|---|---|---|
| `config.toml` | `~/.radiantshield/config.toml` | gateway URL, org, PACS, edge AE, AI dest |
| `profiles.toml` | `~/.radiantshield/profiles.toml` | the per-tag anonymisation profiles |
| `token` | `~/.radiantshield/token` | a long-lived **edge token** (no password needed) |
| `README.txt` | — | install steps + the AE/port to register in the PACS |
| `rshield` (when bundled) | on `PATH` | the self-contained binary |

Setup on the hospital box:

```bash
mkdir -p ~/.radiantshield
cp config.toml profiles.toml token ~/.radiantshield/
./rshield doctor          # verifies connectivity; first run generates the PHI key
```

The **PHI encryption key is generated on this box on first use** and never leaves
it — it is *not* in the package.

### Option B — manual install

```bash
pipx install radiantshield-cli      # or: make cli-install (from the repo)
rshield init                        # prompts for gateway URL, org, PACS, edge AE
export RS_PASSWORD='…'
rshield login                       # caches a token
rshield doctor
```

(Distribution forms — binary / Docker / wheel — are covered in §8.)

---

## 3. Core concepts

### Local anonymisation + the local PHI vault
Every study is anonymised on the edge with the configured profile. The original
PHI (PatientName/ID, AccessionNumber, the original StudyInstanceUID, …) is
encrypted and written to a **local SQLite ledger** at `~/.radiantshield/ledger.db`,
keyed by a per-study `alias_id`. Only PHI-free bytes are uploaded.

### The encryption key
A random 32-byte AES key is generated on first run and stored in the **OS
keystore** (macOS Keychain / Windows DPAPI / Linux Secret Service), falling back
to a `0600` key file at `~/.radiantshield/ledger.key`. It is created **at the edge**
and never appears in the package or on the platform.

> **Key/box loss:** the original study always remains in the PACS, so patient data
> is never permanently lost. What's lost on key/box loss is the ability to
> re-identify **AI results that are still in flight**. Keep a backup of the key if
> you use the AI round-trip.

### Profiles
`profiles.toml` defines how each DICOM tag is handled (`keep` / `remove` /
`replace` / `offset`) and a `base_profile` (`strict` / `ai_friendly` / `research`).
The edge applies the **default** profile to every study. Strict is the safe
fallback when no profile is configured.

> **PHI safety net:** after anonymising, every instance is PS3.15-validated. If any
> PHI tag remains (e.g. a profile kept a demographic without the full
> "retain characteristics" assertion), the study is **blocked** and **no files are
> uploaded** — the dashboard shows `blocked`.

### The PHI-free guarantee
The only things that ever leave the edge are: anonymised DICOM, a status event
(alias id, stage, counts), and — if configured — anonymised studies to the AI
vendor. Raw PHI stays in the local ledger.

---

## 4. First-time check: `rshield doctor`

```text
$ rshield doctor
            RadiantShield edge — connectivity
┏━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ Check                ┃ Status ┃ Detail                     ┃
┡━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ gateway health       │ ● ok   │ …/health/live              │
│ authentication       │ ● ok   │ user 'edge-…'              │
│ C-ECHO hospital PACS │ ● ok   │ HOROS@10.0.0.5:11113 …     │
└──────────────────────┴────────┴────────────────────────────┘
```

The checks are **gateway health**, **authentication**, **C-ECHO to the hospital
PACS** (for return-to-PACS), and — when AI forwarding is via C-STORE — **C-ECHO to
the AI destination**. There is deliberately **no DICOM check against the platform**:
the edge uploads over HTTPS, it never C-STOREs to the platform.

`warn` = a setup gap (no password, no PACS configured) and doesn't fail the
command; only `fail` is a real problem.

---

## 5. The two ways studies arrive

| Mode | Trigger | Use |
|---|---|---|
| **Agent** (resident) | PACS auto-routes / pushes studies to the edge | steady-state production |
| **Bulk import** | `rshield import dir` (folder / file / `.zip`) | migrations, backlogs, CD imports |

Both run the *same* pipeline: anonymise → local ledger → upload anonymised + status.

### 5a. Live operation — `rshield agent start`

```bash
rshield agent start --listen-port 11119 --ae RS_EDGE
```

> Bare `rshield agent` still works as a shortcut for `rshield agent start`.

Runs a resident C-STORE SCP. When the PACS pushes a study, the agent anonymises
it, ledgers the PHI, uploads the anonymised study, and (if an AI destination is
configured) forwards it to the AI vendor. With `--stow-port 8089` it also accepts
DICOMweb **STOW-RS** pushes.

**Register the edge in your PACS** as a destination node: `AE = RS_EDGE`,
`Port = 11119`, `IP = <this box's IP>`. For an always-on box, run the agent as a
service (systemd / launchd / Windows Service).

### 5b. Bulk import — `rshield import dir`

```bash
# Whole folder, single file, or a .zip — quote paths with spaces:
rshield import dir "$HOME/Downloads/2nd lot DCM sample"
rshield import dir "$HOME/Downloads/2nd lot DCM sample/IMG-0001-00001.dcm"
rshield import dir "$HOME/Downloads/studies.zip"

rshield import dir /mnt/migration --concurrency 4 --rate 30   # throttle a big run
rshield import dir /mnt/migration --resume import-20260610T…  # crash-safe resume
rshield import status import-20260610T…
```

What happens: the CLI walks the tree (unpacking `.zip` archives in place), groups
by `StudyInstanceUID`, **anonymises each study locally**, stores its PHI in the
local ledger, and uploads the anonymised study + status. A resumable manifest
lives in `~/.radiantshield/jobs/<job-id>/`; re-running is safe.

Typical run:

```text
Discovered 1 studies (5 files, 0 skipped) → job import-20260610T120000Z
● Import complete  ·  1 confirmed  ·  0 failed  ·  0 already done  ·  1 total  ·  5 files sent
```

### Seeing it on the dashboard
Open the platform dashboard → **Study Management**. Imported/received studies
appear with their alias id and stage (`anonymised`), file counts, and you can
download the **anonymised** ZIP — which contains no PatientName/ID/AccessionNumber
and has `PatientIdentityRemoved = YES`.

---

## 6. The AI round-trip (optional)

When an AI destination is configured (in the package, or via `config.toml` /
`RS_AI_*`), the edge also runs the analysis loop — entirely at the edge:

```text
anonymise ─► forward anonymised ─► AI vendor
PACS ◄── C-STORE re-identified ◄── re-identify (local ledger) ◄── AI result
```

- **Forward:** after anonymising, the agent forwards the anonymised study to the
  AI destination via C-STORE or STOW-RS (`ai_transport = cstore | stow`).
- **Return:** the AI result comes back to the agent carrying the anonymised study
  UID. The edge looks up the original PHI in the **local ledger**, re-identifies
  the result, and C-STOREs it to the **hospital PACS** (`pacs_*`).
- **Review gate:** set `review_required = true` to hold studies (anonymise + upload
  only) and *not* auto-forward to AI.

Re-identification can only happen at the edge now — the PHI vault is local.

---

## 7. Configuration reference

`~/.radiantshield/config.toml` (or the package's `config.toml`). Every field is
overridable by the matching env var, which wins.

| Key | Env | Meaning |
|---|---|---|
| `gateway_url` | `RS_GATEWAY_URL` | Platform gateway URL (HTTPS) |
| `username` | `RS_USERNAME` | Login user (manual auth) |
| _(not stored)_ | `RS_PASSWORD` | Password (prefer env / use the baked token) |
| `org_id` | `RS_ORG_ID` | Organisation / site id (scopes the local ledger) |
| `pacs_host` / `pacs_port` / `pacs_ae` | `RS_PACS_*` | Hospital PACS (return-to-PACS + doctor) |
| `edge_ae` | `RS_EDGE_AE` | This edge's DICOM AE title (≤ 16 chars) |
| `edge_listen_port` | `RS_EDGE_LISTEN_PORT` | Agent C-STORE listen port |
| `ai_transport` | `RS_AI_TRANSPORT` | `none` \| `cstore` \| `stow` |
| `ai_dest_ae` / `ai_dest_host` / `ai_dest_port` | `RS_AI_DEST_*` | AI C-STORE target |
| `ai_dest_url` | `RS_AI_DEST_URL` | AI DICOMweb STOW-RS base URL |
| `review_required` | — | Hold studies for approval before AI forward |
| _(env only)_ | `RS_LEDGER_KEY` | Override the PHI key (base64, 32 bytes; testing) |
| _(directory)_ | `RS_HOME` | Relocate all edge state (multi-profile) |

Local state under `~/.radiantshield/`: `config.toml`, `profiles.toml`, `token`,
`ledger.db` (PHI vault), `ledger.key` (fallback key), `jobs/` (import manifests).

---

## 8. Distribution

| Form | Build | Edge box needs | Air-gap? |
|---|---|---|---|
| **Single-file binary** | `make cli-binary` | nothing | ✅ |
| **Docker image** | `make cli-image` | Docker | ✅ (mirror image) |
| **Wheel** | `make cli-wheel` → `pipx install <whl>` | Python ≥ 3.12 + index | ❌ |

The binary and image are self-contained (no Python, all deps baked) — right for
locked-down / air-gapped hospital boxes. PyInstaller can't cross-compile, so build
each OS binary on that OS. See [packages/cli/README.md](../packages/cli/README.md)
for the per-OS notes.

---

## 9. Troubleshooting

| Symptom | Cause & fix |
|---|---|
| `rshield: command not found` | Install dir not on `PATH` (`pipx ensurepath`); or use `uv run rshield` from the repo. `radiantshield` is an equivalent alias. |
| `doctor`: authentication `● warn` | No password/token. Set `RS_PASSWORD` + `rshield login`, or use a package with a baked `token`. |
| `doctor`: C-ECHO hospital PACS fails | Your edge AE isn't registered in the PACS, or wrong host/port. Add the edge as a node (AE `RS_EDGE`, the listen port, this box's IP). |
| Study shows `blocked` on the dashboard | PS3.15 validation found residual PHI (often a profile that keeps a demographic without keeping all four). No files were uploaded — fix the profile. |
| Import needs auth now | Yes — the edge uploads to the platform, so `import`/`agent` need a token (baked or via `rshield login`). |
| Re-running an import duplicates? | No — the platform de-duplicates by study; `--resume` skips confirmed studies. |
| `Invalid 'ae_title' … 16 characters` | DICOM AE titles are ≤ 16 chars. |
| AI result not returning to PACS | Check `pacs_*` is set, the result carries the anonymised study UID, and the local ledger has the entry (`ledger.db`). |

---

## 10. PHI / security model (what leaves the box)

| Leaves the edge | Never leaves the edge |
|---|---|
| Anonymised DICOM (PHI-free) | Raw DICOM / PHI |
| Status events (alias id, stage, counts) | The PHI↔alias ledger (`ledger.db`) |
| Anonymised studies → AI vendor | The encryption key |

The platform stores only anonymised studies + status. Re-identification happens
exclusively at the edge using the local ledger.

---

## See also
- [`packages/cli/README.md`](../packages/cli/README.md) — quick reference
- [`docs/adr/0001-edge-anonymisation.md`](adr/0001-edge-anonymisation.md) — the architecture decision
- [`docs/APPLICATION_OVERVIEW.md`](APPLICATION_OVERVIEW.md) — platform overview
