# RadiantShield

**Edge DICOM anonymisation — ensures PHI never leaves the box.**

RadiantShield anonymises medical imaging studies (CT, MR, X-ray, ultrasound) at
the **edge** — on a machine inside the hospital firewall, next to the PACS. Raw
patient data is de-identified *where it lives*; only PHI-free DICOM and non-PHI
status events ever cross the firewall. The encrypted PHI↔alias ledger and the
encryption key stay on the edge box, so re-identification is possible later but
only at the source.

---

## Why edge anonymisation

The conventional model ships raw studies to a cloud service to be scrubbed —
which means **PHI leaves the building before it's removed**. RadiantShield
inverts that: anonymisation, the local PHI vault, and re-identification all run
at the edge ([ADR 0001](docs/adr/0001-edge-anonymisation.md)). The platform is a
**status dashboard + package builder** — it never sees patient data.

```text
   HOSPITAL NETWORK  ("the edge")          │ firewall │      OUTSIDE
 ┌────────────────────────────────────┐    │          │
 │ PACS ──► rshield (edge agent)        │    │          │
 │          • anonymise (PS3.15)        │ ───┼──────────┼──► platform DASHBOARD
 │          • burnt-in pixel redaction  │   anonymised + status (no PHI)
 │          • local PHI ledger (AES)    │    │          │
 │          • re-identify results       │ ───┼──────────┼──► AI vendor (anonymised)
 │   ▲                    │             │    │          │
 │   └── return to PACS ◄─┘ re-identified│    │          │
 └────────────────────────────────────┘    │          │
        RAW PHI NEVER LEAVES THIS BOX  ──────┘
```

---

## What it does

- **Metadata anonymisation — full PS3.15.** Applies the complete DICOM PS3.15
  Table E.1-1 de-identification profile (~600 action-coded tags: remove / blank /
  dummy / remap-UID), recursing into nested sequences and stripping private
  blocks. A fresh `StudyInstanceUID` and a public `alias_id` (UUID) replace the
  originals.
- **Burnt-in pixel PHI redaction.** Text painted *into the image pixels*
  (ultrasound banners, scanned forms, secondary-capture screenshots) lives in
  `PixelData`, not a tag — so metadata scrubbing can't touch it. RadiantShield
  runs OCR ([RapidOCR](https://github.com/RapidAI/RapidOCR), ONNX) → matches each
  text region against this study's ledger PHI (fuzzy, OCR-tolerant) **and**
  [Presidio](https://github.com/microsoft/presidio) for generic PII → blacks out
  only the matching regions with OpenCV, preserving clinically-useful text. The
  OCR stack is **bundled into the binary** and runs **fully offline** — no pip
  install, no model download, no network.
- **Local encrypted PHI ledger.** The original PHI (PatientName/ID, dates,
  accession, original UIDs) is encrypted (AES-256-GCM) into a local SQLite ledger
  keyed by `alias_id`. The key is generated on the box on first run and stored in
  the OS keystore (Keychain / DPAPI / Secret Service), never in the package.
- **Re-identification at the edge.** AI results returned against an anonymised
  study are re-identified locally from the ledger and C-STORE'd back to the
  hospital PACS. PHI is restored only at the source.
- **Assurance gate.** A separate verifier (`rshield gate start`) double-checks
  files an upstream tool *claims* are already anonymised — scoring every PS3.15
  field to tell real PHI from fake placeholders **and** scanning pixels for
  burnt-in text — and reports a fail-safe pass/fail. See
  [docs/assurance-gate-explained.md](docs/assurance-gate-explained.md).
- **PS3.15 safety net.** After anonymising, every instance is PS3.15-validated;
  if any PHI tag (or burnt-in region) remains, the study is **blocked** and **no
  files are uploaded** — surfaced as `blocked` on the dashboard.

---

## Architecture

Two halves, connected only over HTTPS:

| Half | What it is | Sees PHI? |
|---|---|---|
| **Edge** (`rshield` CLI/agent) | Runs in the hospital, anonymises, holds the ledger + key, re-identifies | **Yes — and it stays here** |
| **Platform** (Docker Compose stack) | Status dashboard, study management, edge-package builder | **Never** |

The platform is a microservices stack (FastAPI gateway, Next.js 15 dashboard,
Postgres, Valkey, MinIO) for status, audit, and building the per-hospital edge
package. Full platform internals are in
[docs/APPLICATION_OVERVIEW.md](docs/APPLICATION_OVERVIEW.md) and
[CLAUDE.md](CLAUDE.md).

```text
PACS ──C-STORE──► rshield (edge) ──anonymise──► local AES ledger (PHI stays)
                       │
                       └──HTTPS──► platform dashboard  (anonymised + status only)
```

---

## What leaves the box

| Leaves the edge | Never leaves the edge |
|---|---|
| Anonymised DICOM (PHI-free) | Raw DICOM / PHI |
| Status events (alias id, stage, counts) | The PHI↔alias ledger (`ledger.db`) |
| Anonymised studies → AI vendor | The encryption key |

---

## Quick start (edge CLI)

The hospital downloads a single self-contained binary — no Python, no Docker, no
network needed at runtime. The OCR/pixel-redaction stack is baked in.

```bash
mkdir -p ~/.radiantshield
cp config.toml profiles.toml token ~/.radiantshield/   # from the edge package
./rshield doctor                                        # check connectivity; first run makes the PHI key

# Receive live from the PACS (register this AE/port as a node in the PACS):
./rshield agent start --listen-port 11119 --ae RS_EDGE

# Or bulk-import a folder / file / .zip:
./rshield import dir "$HOME/studies"
```

The ledger is unlocked with a numeric PIN (≥ 4 digits); once entered it is cached
for a few minutes so repeated commands don't re-prompt. Full guide:
[docs/edge-cli-guide.md](docs/edge-cli-guide.md).

### Building the binaries

PyInstaller can't cross-compile, so each OS builds on its own runner. Mac/Linux
are local `make` targets; the Windows exe and the Intel-Mac binary come from the
`cli-release` GitHub Actions workflow (which also bakes all four into the gateway
image).

```bash
make cli-dist-mac      # macOS (host arch), OCR bundled
make cli-dist-linux    # Linux x86_64 via Docker, OCR bundled
gh workflow run cli-release.yml --ref <branch>   # all OS + bake
```

See [docs/cli-distribution.md](docs/cli-distribution.md).

---

## Platform (local dev)

```bash
make up        # build + start the full stack
make test      # all pytest sessions
make lint      # ruff + mypy
make down      # stop (preserve volumes)
```

Dashboard at `http://localhost:3001`, gateway API at `http://localhost:8000`.

---

## Repository layout

```
radiant-shield/
├── packages/
│   ├── anonymiser/   # the single audited anonymisation core (PS3.15 + pixel redaction + crypto)
│   ├── cli/          # the rshield edge CLI / agent / assurance gate
│   └── shared/       # internal library shared by platform services
├── services/         # platform microservices (gateway, dashboard, anon_engine, ledger, audit, …)
├── infra/            # Postgres init + migrations, Prometheus, Grafana
├── scripts/          # codegen + ops scripts (e.g. PS3.15 table generation)
└── docs/             # guides, ADRs, plans, post-mortems
```

---

## Security model

- `study_instance_uid` is **never** returned in any client-facing API response —
  only the `alias_id` (UUID).
- PHI is encrypted at rest (AES-256-GCM); the key is generated and held at the
  edge and is never in the edge package or on the platform.
- OCR for burnt-in PHI runs **in-process on the edge** — the pixels are PHI, so
  they are never sent off-box for analysis.
- Reports and logs never print real PHI; only values confirmed to be placeholders
  are ever quoted.

---

## Documentation

| Doc | What's in it |
|---|---|
| [docs/edge-cli-guide.md](docs/edge-cli-guide.md) | Full `rshield` edge CLI user guide |
| [docs/cli-distribution.md](docs/cli-distribution.md) | Per-OS binary build + distribution |
| [docs/assurance-gate-explained.md](docs/assurance-gate-explained.md) | How the assurance gate decides pass/fail |
| [docs/APPLICATION_OVERVIEW.md](docs/APPLICATION_OVERVIEW.md) | Platform internals, services, data flow |
| [docs/adr/0001-edge-anonymisation.md](docs/adr/0001-edge-anonymisation.md) | Why anonymisation runs at the edge |
| [docs/setup-mac.md](docs/setup-mac.md) · [setup-linux.md](docs/setup-linux.md) · [setup-windows.md](docs/setup-windows.md) | Per-OS edge setup |
| [CLAUDE.md](CLAUDE.md) | Full developer reference for the platform stack |
| [DEVLOG.md](DEVLOG.md) | Decision log — the *why* behind the code |
