# DICOM Anonymisation & Restoration Platform — Architecture Diagram

---
title: feat: DICOM Anonymisation SaaS — Architecture Diagram
type: feat
status: active
date: 2026-03-24
---

## Overview

Three polished HTML diagrams for the DICOM PHI/PII Anonymisation & Restoration Platform:

- `dicom-saas-architecture-client.html` — client-facing, high-level (no Prometheus)
- `dicom-saas-architecture-technical.html` — internal, full technical detail (with Prometheus + Grafana)
- `dicom-saas-architecture-sequence.html` — happy path sequence diagram (both phases)

---

## Architectural Decisions (Source of Truth)

| Decision | Detail |
|---|---|
| **Our scope** | Receive DICOM from PACS → anonymise → deliver anonymised DICOM → accept processed file back → restore → return to PACS. |
| **Client triggers everything** | All operations (anonymise, download, restore) are initiated by the client (PACS operator). We do not push. |
| **Ingest → MinIO immediately** | DICOM SCP stores raw file to `originals/` the moment it arrives, before any processing. |
| **Three MinIO buckets** | `originals/` raw DICOM · `anonymised/` PHI-free output · `processed/` third-party processed file submitted by client for restoration. |
| **Outbound delivery (two options)** | (A) Client/PACS pulls anonymised file via `GET /studies/{alias_id}/anonymised` and forwards to third party. (B) Platform pushes via DICOM SCU to a configured third-party endpoint. PACS/client is responsible for the actual third-party handoff. |
| **Restore from client upload** | Restore accepts a `POST /studies/{alias_id}/restore` with the processed DICOM as a multipart body. Platform stores it to `processed/` bucket. Restore Engine reads from `processed/` — NOT from `anonymised/`. |
| **Two external actors** | PACS (left — hospital system, C-STORE in/out) and Third Party (right — AI/tele-rad/research, REST or DICOM). |
| **DICOM SCP + SCU** | Single DICOM Adapter handles both inbound C-STORE (from PACS) and optional outbound C-STORE (to third party). |
| **Observability** | Prometheus + Grafana for metrics, dashboards, per-tenant billing counters. Technical diagram only. |
| **Async processing** | Redis Study Queue decouples ingest from processing and absorbs bursts. |
| **Stateless workers** | Anon and Restore engines read/write from MinIO; no local state. Scale horizontally. |

---

## Components

### External Actors
| Actor | Side | Notes |
|---|---|---|
| RIS / PACS | Left | C-STORE in (port 11112) + C-STORE return. Client that triggers all operations. |
| Third Party | Right | AI vendor / tele-rad / research. Receives anonymised DICOM, returns processed version. |

### Zone 1 — Ingestion & Auth
| Component | Role |
|---|---|
| DICOM SCP + SCU | Inbound C-STORE from PACS · AE Title validate · stores raw to `originals/` · optional outbound C-STORE to third party |
| REST API | `GET /studies/{id}/anonymised` (download) · `POST /studies/{id}/restore` (upload processed DICOM + alias_id) |
| Auth Service | JWT · RBAC · SSO · LDAP |
| Admin Dashboard | Studies · metrics · audit viewer · RBAC-gated |

### Zone 2 — Orchestration Gateway
| Component | Role |
|---|---|
| FastAPI Gateway | Central hub · auth middleware · tenant routing · rate limiting |
| Study Queue (Redis) | Async jobs · burst absorption · anon_jobs + restore_jobs |
| Prometheus + Grafana | *(Technical diagram only)* Metrics scrape · dashboards · per-tenant billing |

### Zone 3 — Core Processing (Stateless)
| Component | Role |
|---|---|
| Anonymisation Engine | Reads `originals/` · strips 35+ PHI tags · alias_id · SHA-256 · writes `anonymised/` · Pixel PHI sub-module |
| Restore Engine | Reads `processed/` (client-uploaded) · fetches PHI from Ledger · re-injects · SHA-256 verify · returns via GW → SCP → PACS |

### Zone 4 — Object Storage (MinIO) — Three Buckets
| Component | Role |
|---|---|
| originals/ | Raw DICOM from PACS · AES-256 at rest · internal only |
| anonymised/ | PHI-free output · alias_id filename · delivered to third party via REST or SCU |
| processed/ | Third-party processed DICOM · client uploads via REST POST · read by Restore Engine |

### Zone 5 — Security, Audit & Data
| Component | Role |
|---|---|
| Secure Ledger | AES-256-GCM · PHI ↔ alias_id · client-controlled key per org_id |
| Audit Log | Immutable append-only · tamper-evident · all event types |
| Alias Ledger DB | PostgreSQL |
| Audit DB | PostgreSQL |

---

## Key Flows (14 numbered + observability)

| # | From | To | Label |
|---|---|---|---|
| 1 | PACS | DICOM SCP | C-STORE inbound · port 11112 |
| 2 | DICOM SCP | originals/ | Store raw DICOM on arrival (before processing) |
| 3 | SCP / REST | API Gateway | Authenticated request |
| 4 | API Gateway | Study Queue | Enqueue job |
| 5 | Study Queue | Anon Engine | Pick up anon job |
| 6 | originals/ | Anon Engine | Read raw DICOM (dashed = read) |
| 7 | Anon Engine | anonymised/ | Write PHI-free DICOM |
| 8 | Anon Engine | Secure Ledger | Store encrypted PHI ↔ alias_id |
| **13** | **anonymised/** | **Third Party** | **REST GET download or DICOM SCU push · client/PACS forwards** |
| **14** | **Third Party** | **processed/** | **REST POST /restore (processed DICOM + alias_id) → stored to processed/** |
| 9 | Study Queue | Restore Engine | Pick up restore job |
| 10 | Restore Engine | Secure Ledger | Lookup + decrypt PHI by alias_id |
| **11** | **processed/** | **Restore Engine** | **Read client-uploaded processed DICOM (dashed = read) — NOT anonymised/** |
| 12 | Restore Engine | PACS via SCP | C-STORE return · PHI re-injected · SHA-256 verified |
| ★ | All services | Audit Log | Async event logging (dashed) |
| ◆ | All services | Prometheus | Metrics scrape (technical only) |

---

## Visual Design Spec

### Colours
| Zone | Colour |
|---|---|
| PACS (external) | Amber `#fbbf24` |
| Zone 1 — Ingestion & Auth | Sky blue `#38bdf8` |
| Zone 2 — Gateway | Blue `#60a5fa` · glow on API GW |
| Zone 3 — Processing | Indigo `#818cf8` |
| Zone 4 — Storage | Purple `#a78bfa` |
| Zone 5 — Ledger | Teal `#2dd4bf` |
| Zone 5 — Audit | Green `#34d399` |
| Solid arrows | Primary / write |
| Dashed arrows | Read / return / async |

### Box Sizing — Compact, Balanced, Fixed Width

Nodes must **not** stretch to fill zone width. Fixed compact widths with visible whitespace on sides:

| Row | Node count | Node width | Node height | Gap between |
|---|---|---|---|---|
| Zone 1 | 4 nodes | 170 px | 70 px | 14 px |
| Zone 2 (client) | 2 nodes | GW=300 px · Queue=180 px | 48 px | 14 px |
| Zone 2 (technical) | 3 nodes | GW=286 px · Queue=174 px · Prom=180 px | 58 px | 14 px |
| Zone 3 | 2 nodes | 204 px each | 82 px (Anon taller w/ Pixel sub-badge) | wide gap (352px) |
| Zone 4 | **3 nodes** | 204 px each | 44 px | 74 px gap each |
| Zone 5 services | 2 nodes | 204 px each | 52 px | wide gap (352px) |
| Zone 5 DB pills | 2 pills | 180 px each | 22 px | — |

**Three-column vertical alignment (Zones 3/4/5):**
- Left column `cx=310`: Anon Engine → originals/ → Secure Ledger
- Middle column `cx=588`: anonymised/ bucket only (shared transit layer)
- Right column `cx=866`: Restore Engine → processed/ → Audit Log
- Spacing formula: `(906 − 3×204) / 4 = 74 px` per gap/side-pad

**Canvas:** `viewBox="0 0 1180 560"` — extra 120px on right for Third Party node

### Arrow Routing Corridors

| Corridor | x position | Used by |
|---|---|---|
| PACS inbound | x=103 (outside left boundary) | Arrow #1 (amber solid) |
| PACS return | x=112 (outside left boundary) | Arrow #12 (amber dashed) |
| SCP → MinIO inner-left lane | x=155 (inside boundary, left of left-col x=208) | Arrow #2 (violet solid) |
| Anon → Ledger left margin | x=155 (same left-margin lane) | Arrow #8 (teal solid) |
| Restore → Ledger mid corridor | x=449 (gap between originals/ x=412 and anonymised/ x=486) | Arrow #10 (teal solid) |
| Anonymised → Third Party (outbound) | y=305 (gap between Zone 3 bottom=300 and Zone 4 top=308) | Arrow #13 (orange solid) |
| Third Party → processed/ (inbound) | x=1050 (right boundary corridor) | Arrow #14 (orange dashed) |
| Audit async | x=990 (right boundary wall) | Audit dashed lines |

### Non-congestion Rules
- Maximum 3 lines of text per node at ≤7px font size
- Nodes have significant whitespace on left and right inside their zone
- All arrows carry a numbered badge circle (r=9) with no inline text labels
- Audit dashed lines: stroke 0.8–0.9, opacity 0.35–0.65, routed along right boundary wall
- Read arrows (MinIO↔Engines): dashed, stroke 1.2, opacity 1.0
- Response/return arrows: dashed, stroke 1.2–1.4

### Sequence Diagram Design Spec

`dicom-saas-architecture-sequence.html` — full interaction trace for both phases:

| Item | Value |
|---|---|
| Canvas | `viewBox="0 0 1280 840"` |
| Participants | 9 (PACS · SCP · API GW · Queue · Anon Engine · MinIO · Sec Ledger · Restore · Audit) |
| Lifeline spacing | 140 px between participant centres |
| Arrow step | 28 px vertical spacing |
| Phase 1 band | `y=62..414` — Anonymisation |
| Phase 2 band | `y=426..818` — Restoration |
| Activation bars | Thin `w=6` filled rectangles on lifeline during active period |
| Internal notes | Rounded rect boxes (e.g. Pixel PHI Detection, Re-inject PHI) |
| Solid arrows | Requests / writes |
| Dashed arrows | Responses / reads |
| Step count | 22 numbered steps |

---

## What NOT to Show

- Kubernetes pod/namespace / Docker Compose internals
- DB schema columns
- Resource limits / HPA configs
- Internal port numbers except C-STORE 11112

---

## Acceptance Criteria

### Architecture Diagrams (client + technical)
- [ ] All 14 numbered connections + observability shown with badge circles
- [ ] **Third Party node** on right side (mirroring PACS on left)
- [ ] **Three-bucket Zone 4**: originals/ · anonymised/ · processed/ — equal 74px spacing
- [ ] **Three-column vertical alignment** — left cx=310 · middle cx=588 · right cx=866
- [ ] Arrow #13 anonymised/ → Third Party (delivery, via y=305 gap corridor)
- [ ] Arrow #14 Third Party → processed/ (inbound upload, via x=1050 right corridor, dashed)
- [ ] Arrow #11 processed/ → Restore (straight vertical up, dashed — NOT anonymised/)
- [ ] Arrow #8 Anon → Ledger (left margin lane x=155)
- [ ] Arrow #10 Restore → Ledger (mid corridor x=449, Z3 gap)
- [ ] DICOM SCP + SCU label on Zone 1 node
- [ ] REST API updated to show download + upload endpoints
- [ ] Zone backgrounds give context, nodes clearly inside with whitespace
- [ ] Prometheus + Grafana in technical diagram only
- [ ] Compliance badges: HIPAA · GDPR · DPDP 2023 · IT Act 2000
- [ ] Legend table below SVG
- [ ] Canvas 1180px wide · fits in browser window

### Sequence Diagram
- [x] 9 participants with clear lifelines
- [x] Two distinct phase bands (Phase 1 Anonymisation · Phase 2 Restoration)
- [x] Activation bars on key components
- [x] 22 numbered steps covering full happy path
- [x] Internal operation notes (Pixel PHI Detection · Re-inject PHI)
- [x] Solid / dashed distinction for requests vs responses / reads
- [x] Legend row at bottom of SVG
