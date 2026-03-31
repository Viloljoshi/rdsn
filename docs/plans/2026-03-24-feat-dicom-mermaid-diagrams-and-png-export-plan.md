---
title: "feat: DICOM diagrams in Mermaid + PNG export"
type: feat
status: active
date: 2026-03-24
---

# feat: DICOM Diagrams in Mermaid + PNG Export

## Overview

Convert the three existing HTML/SVG diagrams into Mermaid source files (`.mmd`) and
generate high-resolution PNG exports using the Mermaid CLI (`mmdc`).  
**Architecture and content are frozen** — this plan is purely a format conversion and export task.

The three diagrams to convert:

| Source HTML | Mermaid file | PNG output |
|---|---|---|
| `dicom-saas-architecture-client.html` | `dicom-client.mmd` | `dicom-client.png` |
| `dicom-saas-architecture-technical.html` | `dicom-technical.mmd` | `dicom-technical.png` |
| `dicom-saas-architecture-sequence.html` | `dicom-sequence.mmd` | `dicom-sequence.png` |

All files live at workspace root: `/Users/bigstep/Documents/dicom docs/`.

---

## Approach — Mermaid CLI (`mmdc`)

### Why `mmdc`?

| Option | Verdict |
|---|---|
| **Mermaid CLI (`mmdc`)** | ✅ Chosen — runs 100% locally, no internet, fully scriptable, handles all 3 diagram types, dark theme support, high-res PNG with `--scale` flag |
| `mermaid.ink` web API | ❌ Requires internet, URL length limit breaks large diagrams |
| Playwright/Puppeteer | ❌ Heavier setup, duplicates what `mmdc` already does |
| GitHub / GitLab render | ❌ Cannot export PNG programmatically |

`mmdc` is the official Mermaid rendering CLI and is powered by Playwright internally (headless Chromium). It is the canonical tool for Mermaid → image conversion.

---

## Mermaid Diagram Type Mapping

| Diagram | Mermaid syntax | Zones → Mermaid construct |
|---|---|---|
| Client architecture | `flowchart TB` | Each zone → `subgraph` block |
| Technical architecture | `flowchart TB` | Same + Prometheus node in Zone 2 |
| Sequence (happy path) | `sequenceDiagram` | Participants + numbered messages + `Note` blocks for internal operations |

### Mermaid Limitations vs. Custom SVG (accepted trade-offs)

- **Layout control**: `flowchart TB` is auto-ranked by Dagre; exact x/y positions are not supported. Three-column Zone 4 layout will be approximated by node order and subgraph grouping.
- **Arrow routing**: Mermaid routes arrows automatically; specific corridor routing (e.g., `x=155` inner-left lane) is not possible — arrows will still connect the correct nodes.
- **Colour**: Mermaid supports `style` and `classDef` for individual node colours, and `%%{init}%%` for global theme. Full dark-theme matching is achievable.
- **Sub-badges inside nodes**: The "Pixel PHI Detection" nested box inside Anon Engine will be rendered as a separate node linked by an internal edge (dotted), rather than a visual inset box.
- **Result**: Structurally identical, visually close to the HTML versions, export-ready as PNG.

---

## Implementation Plan

### Step 1 — Install Mermaid CLI

```bash
npm install -g @mermaid-js/mermaid-cli
```

Verify:
```bash
mmdc --version
```

Mermaid CLI installs its own Chromium sandbox. No separate browser needed.

---

### Step 2 — Create `mermaid-theme.json`

A shared Mermaid init config (dark background, custom colours matching the HTML diagrams):

**File:** `dicom docs/mermaid-theme.json`

```json
{
  "theme": "dark",
  "themeVariables": {
    "background": "#0d1117",
    "primaryColor": "#0c2240",
    "primaryTextColor": "#e6edf3",
    "primaryBorderColor": "#38bdf8",
    "lineColor": "#6b7280",
    "secondaryColor": "#121232",
    "tertiaryColor": "#092422",
    "edgeLabelBackground": "#161b22",
    "clusterBkg": "#0a1826",
    "clusterBorder": "#1a3254",
    "titleColor": "#e6edf3",
    "fontFamily": "Segoe UI, system-ui, sans-serif",
    "fontSize": "13px"
  }
}
```

---

### Step 3 — Write Mermaid Source Files

#### 3a. `dicom-client.mmd` — Client Architecture

```
%%{init: {"theme":"dark","themeVariables":{"background":"#0d1117","primaryColor":"#0c2240","primaryBorderColor":"#38bdf8","lineColor":"#6b7280","clusterBkg":"#0a1826","clusterBorder":"#1a3254","fontSize":"13px"}}}%%
flowchart TB
    %% External actors
    PACS["🏥 RIS / PACS\nHospital System\nC-STORE in/out"]
    TP["⚡ Third Party\nAI · Tele-rad · Research\nReceives anon · returns processed"]

    subgraph BOUNDARY["CLIENT DEPLOYMENT BOUNDARY"]
        subgraph Z1["ZONE 1 — INGESTION & AUTH"]
            SCP["DICOM SCP + SCU\nInbound C-STORE · port 11112\nAE Title · stores to originals/\nOutbound SCU → third party opt."]
            REST["REST API\nGET /anonymised ·download·\nPOST /restore ·upload processed·\nTLS 1.3 · multipart/form-data"]
            AUTH["Auth Service\nJWT · RBAC · SSO / LDAP\nValidates all requests\nAuth failures → Audit Log"]
            ADMIN["Admin Dashboard\nStudies · Metrics · Audit\nAlias lookup · Billing\nRBAC-gated via Auth"]
        end

        subgraph Z2["ZONE 2 — ORCHESTRATION GATEWAY"]
            GW["⬤ FastAPI Gateway · Central Hub\nAuth middleware · rate limiting · org_id tenant routing · stateless"]
            QUEUE["Study Queue\nRedis · async jobs\nBurst absorption · retry"]
        end

        subgraph Z3["ZONE 3 — CORE PROCESSING · stateless · scales with queue depth"]
            ANON["Anonymisation Engine\n35+ PHI tags · alias_id · SHA-256\n[ Pixel PHI Detection ]\nOCR/CV · burnt-in masking"]
            RESTORE["Restore Engine\nReads processed/ ·client-uploaded·\nRe-injects PHI · SHA-256 verify\nReturns via GW → SCP → PACS"]
        end

        subgraph Z4["ZONE 4 — OBJECT STORAGE · MinIO · S3-compatible · AES-256 at rest"]
            ORIG["originals/\nRaw DICOM · encrypted · internal"]
            ANOND["anonymised/\nPHI-free output · delivered to third party"]
            PROC["processed/\nThird-party result · uploaded by client"]
        end

        subgraph Z5["ZONE 5 — SECURITY, AUDIT & DATA"]
            LEDGER["Secure Ledger Service\nAES-256-GCM · PHI ↔ alias_id\nClient key per org_id"]
            AUDIT["Audit Log Service\nImmutable append-only\nTamper-evident · all events"]
            LEDGERDB[("Alias Ledger DB\nPostgreSQL")]
            AUDITDB[("Audit DB\nPostgreSQL")]
        end
    end

    %% Flow 1 PACS → SCP
    PACS -->|"1 · C-STORE inbound · port 11112"| SCP
    %% Flow 2 SCP → originals/
    SCP -->|"2 · store raw on arrival"| ORIG
    %% Flow 3 SCP/REST → GW
    SCP -->|"3 · auth request"| GW
    REST -.->|"REST calls"| GW
    AUTH -.->|"validates"| GW
    %% Flow 4 GW → Queue
    GW -->|"4 · enqueue job"| QUEUE
    %% Flow 5 Queue → Anon
    QUEUE -->|"5 · pick up anon job"| ANON
    %% Flow 6 originals/ → Anon
    ORIG -.->|"6 · read raw DICOM"| ANON
    %% Flow 7 Anon → anonymised/
    ANON -->|"7 · write PHI-free"| ANOND
    %% Flow 8 Anon → Ledger
    ANON -->|"8 · store PHI ↔ alias_id"| LEDGER
    %% Flow 9 Queue → Restore
    QUEUE -->|"9 · pick up restore job"| RESTORE
    %% Flow 10 Restore → Ledger
    RESTORE -->|"10 · lookup + decrypt PHI"| LEDGER
    %% Flow 11 processed/ → Restore
    PROC -.->|"11 · read processed DICOM"| RESTORE
    %% Flow 12 Restore → GW → SCP → PACS
    RESTORE -.->|"12 · PHI re-injected"| GW
    GW -->|"12 cont · C-STORE return"| SCP
    SCP -->|"12 cont · restored DICOM"| PACS
    %% Flow 13 anonymised/ → Third Party
    ANOND -->|"13 · REST download or SCU push"| TP
    %% Flow 14 Third Party → processed/
    TP -.->|"14 · POST /restore ·processed file + alias_id·"| PROC
    %% Audit async
    ANON -.->|"★ log"| AUDIT
    RESTORE -.->|"★ log"| AUDIT
    GW -.->|"★ log"| AUDIT
    LEDGER -.->|"cross-reference"| AUDIT
    LEDGER --> LEDGERDB
    AUDIT --> AUDITDB
```

#### 3b. `dicom-technical.mmd` — Technical Architecture

Same as `dicom-client.mmd` with the following additions to Zone 2:

```
PROM["Prometheus + Grafana\nMetrics scrape · dashboards\nPer-tenant billing · alerts\nLatency · throughput · queues"]
```

Connected to GW and both engines:

```
GW -.->|"◆ scrape"| PROM
ANON -.->|"◆ metrics"| PROM
RESTORE -.->|"◆ metrics"| PROM
```

Zone 5 also gets additional sub-notes on the PostgreSQL databases (PVC paths, WAL archiving).

#### 3c. `dicom-sequence.mmd` — Sequence Diagram

```
%%{init: {"theme":"dark",...}}%%
sequenceDiagram
    participant PACS as RIS / PACS
    participant SCP as DICOM SCP+SCU
    participant GW as API Gateway
    participant Q as Study Queue
    participant AE as Anon Engine
    participant MIO as MinIO
    participant LDG as Sec. Ledger
    participant TP as Third Party
    participant RE as Restore Engine
    participant AUD as Audit Log

    rect rgb(14, 30, 50)
        Note over PACS,AUD: PHASE 1 — ANONYMISATION
        PACS->>SCP: 1 · C-STORE (DICOM image · port 11112)
        SCP->>MIO: 2 · write originals/ (AES-256 · immediate)
        SCP->>GW: 3 · authenticated handoff (JWT / AE Title)
        GW->>Q: 4 · enqueue anon_job (org_id · study_id)
        Q->>AE: 5 · worker picks anon job (BRPOP)
        AE-->>MIO: 6 · read originals/ (S3 GET)
        Note over AE: Pixel PHI Detection\nOCR/CV · mask burnt-in
        AE->>MIO: 8 · write anonymised/ (alias_id key · PHI-free)
        AE->>LDG: 9 · store PHI ↔ alias_id (AES-256-GCM encrypted)
        AE-->>AUD: 10 · log: anonymised (study_id · org_id · ts)
        GW-->>PACS: 11 · alias_id returned (anon complete · PHI-free)
    end

    rect rgb(30, 15, 5)
        Note over PACS,AUD: PHASE 2 — DELIVER TO THIRD PARTY
        PACS->>MIO: 12 · GET /anonymised (REST download · alias_id)
        MIO-->>PACS: 13 · anonymised DICOM returned to client
        PACS->>TP: 14 · client forwards anonymised DICOM to third party (no PHI)
    end

    rect rgb(30, 15, 5)
        Note over PACS,AUD: PHASE 3 — THIRD PARTY SUBMITS PROCESSED FILE
        Note over TP: [Third Party Process]\nAI / tele-rad / research
        TP-->>PACS: 15 · third party returns processed DICOM to client
        PACS->>GW: 16 · POST /restore (processed DICOM + alias_id)
        GW->>MIO: 16 cont · stored to processed/ bucket
    end

    rect rgb(18, 18, 50)
        Note over PACS,AUD: PHASE 4 — RESTORATION
        GW->>Q: 17 · enqueue restore_job (alias_id · org_id)
        Q->>RE: 18 · worker picks restore job (BRPOP)
        RE-->>MIO: 19 · read processed/ (S3 GET · NOT anonymised/)
        RE->>LDG: 20 · decrypt PHI by alias_id
        LDG-->>RE: 21 · original PHI decrypted (org_id key)
        Note over RE: Re-inject PHI Tags\nSHA-256 integrity verified
        RE-->>AUD: 22 · log: restored
        RE-->>GW: 23 · restored DICOM (PHI fully re-injected)
        GW->>SCP: 24 · route to SCP
        SCP-->>PACS: 25 · C-STORE return (PHI-restored DICOM delivered)
    end
```

---

### Step 4 — Generate PNG exports

Run from the `dicom docs/` directory:

```bash
cd "/Users/bigstep/Documents/dicom docs"

# Client architecture
mmdc -i dicom-client.mmd -o dicom-client.png \
  --backgroundColor "#0d1117" \
  --scale 2 \
  --width 1800

# Technical architecture
mmdc -i dicom-technical.mmd -o dicom-technical.png \
  --backgroundColor "#0d1117" \
  --scale 2 \
  --width 1800

# Sequence diagram
mmdc -i dicom-sequence.mmd -o dicom-sequence.png \
  --backgroundColor "#0d1117" \
  --scale 2 \
  --width 2200
```

`--scale 2` doubles the pixel density (retina-quality).
`--width` sets the viewport width — taller/wider diagrams may need adjustment.

---

### Step 5 — Optional: Generate SVG (lossless / web)

```bash
mmdc -i dicom-client.mmd    -o dicom-client.svg    --backgroundColor "#0d1117"
mmdc -i dicom-technical.mmd -o dicom-technical.svg --backgroundColor "#0d1117"
mmdc -i dicom-sequence.mmd  -o dicom-sequence.svg  --backgroundColor "#0d1117"
```

SVG is infinitely scalable and can be embedded in documents or presentations.

---

### Step 6 — Optional: Batch script

```bash
# File: generate-diagrams.sh
#!/bin/bash
set -e
cd "$(dirname "$0")"
echo "Generating Mermaid PNGs..."
for name in client technical sequence; do
  W=1800; [ "$name" = "sequence" ] && W=2200
  mmdc -i "dicom-${name}.mmd" -o "dicom-${name}.png" \
    --backgroundColor "#0d1117" --scale 2 --width $W
  echo "  ✓ dicom-${name}.png"
done
echo "Done."
```

Run with `bash generate-diagrams.sh` from the project folder.

---

## File Structure After Completion

```
dicom docs/
├── dicom-saas-architecture-client.html      (existing HTML — unchanged)
├── dicom-saas-architecture-technical.html   (existing HTML — unchanged)
├── dicom-saas-architecture-sequence.html    (existing HTML — unchanged)
│
├── dicom-client.mmd                         (NEW — Mermaid source)
├── dicom-technical.mmd                      (NEW — Mermaid source)
├── dicom-sequence.mmd                       (NEW — Mermaid source)
│
├── dicom-client.png                         (NEW — exported PNG @ 2×)
├── dicom-technical.png                      (NEW — exported PNG @ 2×)
├── dicom-sequence.png                       (NEW — exported PNG @ 2×)
│
├── mermaid-theme.json                       (NEW — shared init config)
└── generate-diagrams.sh                     (NEW — optional batch script)
```

---

## Acceptance Criteria

- [ ] `mmdc` installed globally and `mmdc --version` returns without error
- [ ] `dicom-client.mmd` renders all 14 connections with correct directional arrows and node labels
- [ ] `dicom-technical.mmd` includes Prometheus + Grafana node in Zone 2 in addition to all client connections
- [ ] `dicom-sequence.mmd` shows all 4 phases, 25 numbered steps, `Note` blocks for Pixel PHI Detection and Re-inject PHI
- [ ] All three PNGs are generated at `--scale 2` — legible text, no clipping
- [ ] Architecture content is identical to the existing HTML diagrams (no changes to nodes, connections, or labels)
- [ ] All `.mmd` files and `.png` outputs committed to the workspace

---

## Known Constraints

- **Mermaid flowchart layout is automatic** — the Dagre engine positions nodes; exact left/right/column alignment from the SVG cannot be perfectly replicated. Zones will use `subgraph` blocks which are visually grouped but stacked vertically by Dagre, not free-positioned.
- **Sequence `rect` colouring** requires Mermaid ≥ 10.x — verify version after install: `mmdc --version`.
- **Node size** is driven by label length in Mermaid — longer labels produce bigger boxes. Multi-line labels use `\n`.
- **mmdc uses Puppeteer/Chromium** — first run downloads ~120MB Chromium; subsequent runs are fast.

---

## References

- Mermaid CLI: https://github.com/mermaid-js/mermaid-cli
- Mermaid flowchart docs: https://mermaid.js.org/syntax/flowchart.html
- Mermaid sequenceDiagram docs: https://mermaid.js.org/syntax/sequenceDiagram.html
- Mermaid theming: https://mermaid.js.org/config/theming.html
