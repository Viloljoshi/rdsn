# RadiantShield — Client Demo Runbook

**Primary audience:** Lumus Imaging (lumusimaging.com.au) — 150 clinics, 3M exams/year, AI-powered diagnostics
**Format:** 30-minute Zoom call
**Outcome:** Client understands how RadiantShield protects PHI in their AI vendor workflows and asks about a pilot

> **IMPORTANT:** Run the Pre-Demo Smoke Test (Section 3) before every live demo session.
> Never skip it. A failed smoke test on stage is worse than a postponed demo.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Setup](#2-setup)
3. [Pre-Demo Smoke Test](#3-pre-demo-smoke-test)
4. [Demo Script — 30-Minute Zoom Format](#4-demo-script)
   - [Segment 1 — Hook (0–3 min)](#segment-1--hook-03-min-verbal-no-screen-share)
   - [Segment 2 — Live Pipeline (3–15 min)](#segment-2--live-pipeline-315-min)
   - [Segment 3 — AI Routing (15–23 min)](#segment-3--ai-routing-1523-min)
   - [Segment 4 — Compliance Story (23–28 min)](#segment-4--compliance-story-2328-min)
   - [Segment 5 — Next Step Ask (28–30 min)](#segment-5--next-step-ask-2830-min)
5. [Zoom Preparation Checklist](#5-zoom-preparation-checklist)
6. [SHA-256 Presenter Brief](#6-sha-256-presenter-brief)
7. [Troubleshooting](#7-troubleshooting)
8. [Demo Reset](#8-demo-reset)

---

## 1. Prerequisites

Install the following before the demo day. Verify each install with the listed check command.

### Docker Desktop

```bash
# macOS
brew install --cask docker

# Verify
docker --version          # Docker version 27.x or later
docker compose version    # Docker Compose version v2.x or later
```

Allocate at least **4 GB RAM** and **2 CPUs** in Docker Desktop > Settings > Resources.

### dcm4che (storescu + dcmdump)

```bash
# macOS
brew install dcm4che

# Verify
storescu --version    # dcm4che-tools 5.x
dcmdump --version
```

Linux — download the binary zip from https://github.com/dcm4che/dcm4che/releases and
add `dcm4che-<version>/bin` to your `$PATH`.

### curl and jq

```bash
# macOS (both usually pre-installed)
brew install curl jq

# Verify
curl --version
jq --version
```

### Sample DICOM file

A **multi-file CT series** makes the AI routing story most convincing. Download a
de-identified CT series from TCIA (tcia.cancer.gov) — the LIDC-IDRI collection works
well. Save all `.dcm` files to a directory named `sample-study/` in the project root.

The study must contain a `PatientName` tag with a visible value so the PHI diff is
unambiguous. Verify:

```bash
dcmdump sample-study/*.dcm | grep -i PatientName | head -1
# Should show: (0010,0010) PN [LastName^FirstName]
```

If the downloaded files are already anonymized (empty PatientName), use dcm4che's
`dcmgen` or manually embed a test name with pydicom before the demo.

**Single-file fallback:** If a CT series is unavailable, `sample.dcm` (single file in
project root) is accepted by the smoke test commands below.

---

## 2. Setup

### Clone and configure

```bash
git clone <repo-url> dicom-platform
cd dicom-platform

cp .env.example .env
```

### Populate secrets in `.env`

Open `.env` and fill in the four generated values. The one-liners below generate
safe demo values — copy and paste each output into the corresponding variable.

```bash
# JWT signing secret (shared between auth and gateway)
echo "JWT_SECRET=$(openssl rand -hex 32)"

# Argon2 password hashes for the two demo users
# Run once, copy both outputs into .env
python3 -c "
from pwdlib import PasswordHash
ph = PasswordHash.recommended()
print('AUTH_ADMIN_PASSWORD_HASH=' + ph.hash('admin'))
print('AUTH_READONLY_PASSWORD_HASH=' + ph.hash('readonly'))
"

# AES-256-GCM org encryption key
echo "LEDGER_ORG_KEY_DEMO_ORG=$(python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())')"
```

Your `.env` should now contain real values for:
- `JWT_SECRET`
- `AUTH_ADMIN_PASSWORD_HASH`
- `AUTH_READONLY_PASSWORD_HASH`
- `LEDGER_ORG_KEY_DEMO_ORG`

The remaining variables have safe defaults for local demo use.

### Bring up the full stack

```bash
make up
```

Expected: Docker builds all images (first run takes ~3–5 minutes) and starts
13 containers. Watch for errors during build; none should appear.

```bash
# Check that all services are healthy
docker compose ps
```

All services should show `healthy` or `running`. Wait up to 90 seconds for
the slowest services (db-ledger, db-audit) to pass their health checks.

---

## 3. Pre-Demo Smoke Test

Run this checklist before every live demo. Each step must pass before proceeding to the next.

### 3.1 Gateway health

```bash
curl -s http://localhost:8000/health/live | jq .
```

Expected:
```json
{"status": "ok", "service": "gateway"}
```

### 3.2 Dashboard loads

Open http://localhost:3001 in a browser. The login page should render within 2 seconds.

```bash
# CLI equivalent
curl -s -o /dev/null -w "%{http_code}" http://localhost:3001
# Expected: 200
```

### 3.3 Obtain an admin token

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/auth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin&password=admin" \
  | jq -r '.access_token')

echo "TOKEN=${TOKEN:0:40}..."   # Should not be empty
```

### 3.4 Send a DICOM file via C-STORE

```bash
# Multi-file CT series (recommended for demo)
storescu -c DICOM_SCP@localhost:11112 sample-study/

# Single-file fallback
storescu -c DICOM_SCP@localhost:11112 sample.dcm
```

Expected exit code: `0`

### 3.5 Confirm study row created

Wait 3 seconds, then:

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/studies | jq '.studies[0]'
```

Expected: a JSON object with `"status": "receiving"`, `"received"`, or `"anonymising"`.

### 3.6 Wait for anonymisation

```bash
# Poll until status is "anonymised" (usually within 10–15 seconds)
for i in $(seq 1 20); do
  STATUS=$(curl -s -H "Authorization: Bearer $TOKEN" \
    http://localhost:8000/studies | jq -r '.studies[0].status')
  echo "[$i] status=$STATUS"
  [ "$STATUS" = "anonymised" ] && break
  sleep 2
done
```

### 3.7 Download anonymised study (ZIP)

```bash
ALIAS=$(curl -s -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/studies | jq -r '.studies[0].alias_id')

curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/studies/${ALIAS}/anonymised" \
  -o "study_${ALIAS}.zip"

ls -lh "study_${ALIAS}.zip"    # Should be > 0 bytes

# Unzip to get individual .dcm files
mkdir -p anonymised_files
unzip -q "study_${ALIAS}.zip" -d anonymised_files
ls anonymised_files/            # Should list *.dcm files
```

### 3.8 PHI-diff verification (money shot — pre-compute for Zoom)

**Run this before the call and save the output.** Paste it during the demo instead of
running live — avoids dcmdump lag on screenshare.

```bash
# Use the first source file and first anonymised file
SRC_FILE=$(ls sample-study/*.dcm 2>/dev/null | head -1 || echo "sample.dcm")
ANON_FILE=$(ls anonymised_files/*.dcm | head -1)

echo "=== ORIGINAL: PatientName ==="
dcmdump "$SRC_FILE" | grep -i PatientName

echo ""
echo "=== ANONYMISED: PatientName ==="
dcmdump "$ANON_FILE" | grep -i PatientName
```

Save this output to `phi-diff.txt`. During the demo, open a terminal window showing
this pre-computed output — don't re-run dcmdump live.

Expected:
- Original: `(0010,0010) PN [Test^Patient^Name]` (or similar)
- Anonymised: **no output** (tag removed) or `(0010,0010) PN []` (empty)

### 3.9 Restore flow

```bash
# Re-zip the anonymised files to simulate AI-processed output
cd anonymised_files && zip -q "../processed_${ALIAS}.zip" *.dcm && cd ..

# Upload the ZIP as a simulated "AI-processed" result
curl -s -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@processed_${ALIAS}.zip;type=application/zip" \
  "http://localhost:8000/studies/${ALIAS}/restore" \
  | jq .
```

Expected: `{"message": "Restore job enqueued", "alias_id": "<alias>"}` with HTTP 202.

```bash
# Poll until restored
for i in $(seq 1 20); do
  STATUS=$(curl -s -H "Authorization: Bearer $TOKEN" \
    "http://localhost:8000/studies/${ALIAS}" | jq -r '.status')
  echo "[$i] status=$STATUS"
  [ "$STATUS" = "restored" ] && break
  sleep 2
done
```

### 3.10 Audit log check

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/audit-events?alias_id=${ALIAS}" | jq '.events | length'
```

Expected: `2` or more.

**All 10 checks pass? You are ready for the demo.**

---

## 4. Demo Script

> **Lumus context to keep in mind throughout:**
> - 150 clinics across Australia, 3M+ exams/year
> - Already running AI-powered diagnostics (CAD, fracture detection, nodule detection)
> - Uses Intelerad (InteleConnect / InteleViewer) for PACS and referrer workflows
> - Subject to the **Australian Privacy Act 1988** and Australian Privacy Principles (APPs)
> - Their CIO recently led a major AI infrastructure upgrade to accelerate diagnostics

---

### Segment 1 — Hook (0–3 min, verbal, no screen share)

*Do not share your screen yet. Speak directly to camera.*

**[Say]:**

> "Before I show you the platform, I want to start with a question. Lumus processes
> roughly three million studies a year. More and more of those are being sent to AI
> vendors — for nodule detection, fracture CAD, cardiac AI. That's the direction
> you're already going, and it's the right move.
>
> But every time a study leaves your Intelerad environment and goes to an AI vendor,
> it carries raw patient data. Under the Australian Privacy Act, Lumus is responsible
> for where that data goes and how it's handled — even after it leaves your network.
>
> So here's the question: if the Privacy Commissioner called tomorrow and asked 'which
> patients' data went to which AI vendor in the last 30 days, and when' — could you
> answer that in five minutes?
>
> RadiantShield makes that a one-click answer. Let me show you how."

*[Start screen share — switch to the pre-loaded dashboard tab logged in as admin.]*

---

### Segment 2 — Live Pipeline (3–15 min)

*Screen is now shared. Dashboard is open, studies list is visible with at least one
pre-loaded study from the smoke test.*

**[Say]:** "This is the RadiantShield admin dashboard. Everything you see here is
live — it's running locally on my machine right now, same as a production deployment."

Point at the compliance badge strip in the sidebar (HIPAA · GDPR · APA 1988 · DPDP 2023 · IT Act).

**[Say]:** "You can see the APA 1988 badge — Australian Privacy Act. Every control
I'm about to show you maps to a specific Privacy Principle under that act."

---

**[Step 1 — Send via C-STORE]**

Switch to terminal. Type:

```bash
storescu -c DICOM_SCP@localhost:11112 sample-study/
```

**[Say]:** "I'm simulating a PACS system sending a CT study via DICOM C-STORE — the
same protocol your Intelerad system uses for inter-system routing. This is a real
DICOM association, not a file upload."

Wait for the `storescu` success message (`C-STORE-RSP: Success`).

**[Say]:** "The SCP accepted it. Let's watch what happens next."

---

**[Step 2 — Watch status live]**

Switch back to the dashboard studies list tab.

**[Say]:** "Watch the status column."

Point at the status badge cycling: `receiving → received → anonymising → anonymised`.

**[Say]:** "Receiving — the SCP is writing files. Received — the association closed.
Anonymising — our engine is processing. Anonymised — done. Fully automated. No
manual steps, no human in the loop."

Wait for `anonymised` status (10–15 seconds typical).

---

**[Step 3 — PHI diff money shot]**

Switch to the pre-computed `phi-diff.txt` terminal window (do NOT re-run dcmdump live).

**[Say]:** "Now for the important part. Here's the original file — you can see the
patient name tag. Here's the same study after anonymisation."

Point at the output:
```
=== ORIGINAL ===
(0010,0010) PN [Smith^John^A]

=== ANONYMISED ===
                    ← tag completely removed
```

**[Say]:** "The patient name is gone. So are 35 other PHI tags — date of birth,
accession number, institution name — all removed per DICOM PS3.15 Annex E Safe Harbor.
The Study Instance UID is replaced with a new alias, so study-level correlation is
preserved across a multi-series CT. The original UID-to-alias mapping is encrypted
with AES-256-GCM and stored only in our Secure Ledger. It never appears in an API
response, a log entry, or a network packet."

---

**[Step 4 — Study detail]**

Click the study row in the dashboard to open the detail view.

**[Say]:** "From the detail view your team can see the alias ID — a UUID that has no
relationship to the original patient — plus SHA-256 checksums for both the original
and the anonymised study. These are study-level manifests across all files in the
series, not per-file checksums."

---

### Segment 3 — AI Routing (15–23 min)

*This is the differentiator for Lumus. Take your time here.*

Navigate to **AI Routing → Routing Rules** in the sidebar.

**[Say]:** "This is where Lumus's workflow gets defined. Every study that comes
through RadiantShield is evaluated against these rules in priority order. A rule
says: 'If this study matches these conditions, route it to this AI vendor
automatically — with this anonymisation profile.'"

---

**[Step 1 — Show a routing rule]**

If a demo rule exists in the list, point to it. Otherwise click **Add Rule** and
walk through the form fields without saving.

**[Say]:** "A rule has three parts. Conditions — for example, Modality equals CT,
or Body Part Examined equals CHEST. These match against DICOM tags extracted from
the incoming study. Destination — which AI vendor receives it. And profile — how
aggressively to strip PHI before sending."

Point at the **assurance gate** indicator (ShieldCheck icon) if visible.

**[Say]:** "This shield icon means the PHI assurance gate is enabled on this rule.
Before RadiantShield forwards the study, it runs a validation pass to confirm no
PHI escaped the anonymisation step. If it finds a problem, it holds the study and
flags it in the Review Queue rather than sending dirty data."

---

**[Step 2 — Show destinations]**

Navigate to **AI Routing → Destinations**.

**[Say]:** "Each AI vendor is a configured destination. RadiantShield supports three
protocols — DICOM C-STORE for vendors that speak native DICOM, DICOMweb for cloud
AI APIs, and REST for vendors with custom HTTP endpoints. You configure it once per
vendor. Routing rules then reference the destination by name."

Point at a destination row if one exists.

**[Say]:** "The destination also defines how results come back. If the vendor returns
a result study, RadiantShield can receive it, re-inject the original patient identity
from the encrypted ledger, and make the restored study available for Intelerad to pull.
Your radiologist sees the AI finding linked to the right patient — with no manual
re-linking step."

---

**[Step 3 — Result delivery story]**

Navigate back to the Studies list. Click the study and show the **Upload Processed File**
button (or describe it if not yet in restored state).

**[Say]:** "In production, result delivery is automated — the AI vendor posts back to
RadiantShield, which triggers the restore engine. For this demo I'll show the manual
path: upload the AI-processed ZIP here, and the restore engine re-injects the PHI."

If time allows, perform the upload and show the status transition `anonymised → restoring → restored`.

---

### Segment 4 — Compliance Story (23–28 min)

Navigate to **Audit Log** in the sidebar.

**[Say]:** "Every event that touches a study is logged here — anonymised, forwarded,
result received, restored, downloaded. Each entry has a timestamp, the organisation,
the actor, and the outcome. The log is append-only: no service can overwrite or delete
entries."

Filter by the current study's alias ID to show a focused event trail.

**[Say]:** "The Privacy Commissioner asks: show me every study that went to your
fracture-detection AI vendor in March. You filter by destination, set the date range,
and export. The answer takes thirty seconds, not a manual audit."

Point at the compliance badge strip again in the sidebar.

**[Say]:** "APA 1988 — Australian Privacy Act. APP 11 requires security safeguards
for health information. Every control we've demonstrated directly satisfies that
requirement: PHI encrypted at rest, de-identified before leaving your network, full
audit trail, no third-party access to plaintext patient data."

---

### Segment 5 — Next Step Ask (28–30 min)

*End screen share. Return to direct camera.*

**[Say]:**

> "What you've seen is a fully running system — DICOM ingest, automated anonymisation,
> AI routing, result re-identification, and a complete audit trail. Everything Lumus
> needs to expand your AI vendor program without Privacy Act exposure.
>
> The natural next step is a pilot on a real workflow — even a single study type from
> a handful of clinics. We'd work with your PACS and IT team to configure the Intelerad
> integration and one destination rule.
>
> What would that evaluation process look like on your side? Who would be involved?"

*Wait. Let them answer. Do not fill the silence.*

---

## 5. Zoom Preparation Checklist

Run these the day before and the morning of the call.

**Day before:**
- [ ] Run `make demo-reset` and bring stack up clean
- [ ] Run full smoke test (Section 3) end-to-end
- [ ] Download and prepare CT series DICOM sample (multi-file)
- [ ] Pre-compute `phi-diff.txt` and save it — open it in a terminal window
- [ ] Configure at least one demo routing rule and one demo destination in the dashboard
- [ ] Rehearse the full demo once aloud — time it (target: ≤28 min)

**Morning of the call (≥1 hour before):**
- [ ] `make demo-reset` — clean state
- [ ] Run smoke test — all 10 checks pass
- [ ] Open two browser tabs:
  - Tab 1: http://localhost:3001/login (login page)
  - Tab 2: http://localhost:3001/studies (logged in as admin, studies list populated)
- [ ] Open a terminal window with `phi-diff.txt` already displayed
- [ ] Open a second terminal window ready for the `storescu` command
- [ ] Close all unrelated browser tabs and applications
- [ ] Test screen share in Zoom — confirm resolution is readable
- [ ] Mute Slack/notifications

**What NOT to show:**
- MinIO console (http://localhost:9001) — internal implementation detail, not client-facing
- `docker compose ps` output
- `.env` file contents or setup scripts
- Long polling loops from the smoke test

---

## 6. SHA-256 Presenter Brief

When the restore step completes, the platform logs two study-level manifest checksums:
- `sha256_original`: SHA-256 over a sorted list of `(sop_uid, file_sha256)` pairs for all original DICOM files
- `sha256_restored`: SHA-256 over a sorted list of `(entry_name, file_sha256)` pairs for all restored files

**These values will differ.** The restored files have more bytes because PHI tags were
re-injected. This is **expected and correct**.

If the audience asks: *"Why don't the checksums match?"*

Answer: *"They're not meant to. The original files had PHI stripped and UIDs replaced.
The restored files have those values re-injected from our encrypted ledger. The two
checksums together prove that both transformations happened and that we can account for
every file at every stage of the pipeline — original, anonymised, and restored."*

---

## 7. Troubleshooting

### storescu fails with "Connection refused"

```bash
docker compose ps dicom-scp
docker compose logs dicom-scp --tail=20
lsof -i :11112
```

Common cause: `dicom-scp` failed its healthcheck. Solution: `make down && make up`.

### Study stays at "receiving" — never anonymises

```bash
docker compose logs anon-engine --tail=30
```

Common causes:
- `REDIS_URL` mismatch in `.env`
- Valkey password contains special characters (must be alphanumeric only)
- `anon-engine` crashed on startup (check logs)

### Dashboard blank / "Failed to load"

```bash
# Check CORS headers
curl -s -H "Origin: http://localhost:3001" \
  -H "Access-Control-Request-Method: GET" \
  -X OPTIONS http://localhost:8000/studies \
  -v 2>&1 | grep -i "access-control"

# Check NEXT_PUBLIC_API_URL
docker compose exec dashboard env | grep NEXT_PUBLIC
```

If CORS headers missing: check `FRONTEND_ORIGIN=http://localhost:3001` in `.env`.
If `NEXT_PUBLIC_API_URL` missing: rebuild with `make up`.

### Routing Rules or Destinations page shows empty when demo rules exist

Hard-refresh the browser (Cmd+Shift+R). Check `docker compose logs gateway --tail=20`
for 500 errors on `/routing-rules` or `/destinations` endpoints.

### Gateway returns 502 on /audit-events

```bash
docker compose logs audit-log --tail=20
docker compose restart audit-log
```

### Status stuck at "restoring"

```bash
docker compose logs restore-engine --tail=30
```

Common cause: `secure-ledger` returned 404 for alias_id (ledger entry not written
during anonymisation). Check `docker compose logs anon-engine` for ledger write errors.

### "SWR not updating" — status doesn't change in browser

1. Open DevTools → Network — confirm requests to `/studies` every 5 seconds
2. Check for 401 (token expired) — log out and back in
3. Hard-refresh (Cmd+Shift+R)

---

## 8. Known Limitations (Demo Scope)

These are intentional demo-scope trade-offs, not bugs.

**Multi-association fragmented sends:** If a PACS sends files across two separate
C-STORE associations, only files present when the anonymisation engine processes the
job are included. For demo, always send all files in a single `storescu` call.

**No outbound C-STORE from restore engine:** Restored studies are available via REST
download (`GET /studies/{alias_id}/restored`). DICOM SCU push back to Intelerad is a
production configuration item outside demo scope.

**Unauthenticated C-STORE on port 11112:** Any host that can reach port 11112 can
send studies. Port 11112 should not be exposed to the public internet — the Docker
bridge network provides isolation in local demo deployments.

**SSRF risk in `POST /deliver`:** The `destination_host` and `destination_port` fields
are user-controlled. In production, restrict to a PACS destination allowlist.

**Private tag warnings: hex group IDs only — element content not inspected**

When the assurance gate logs a private tag warning, it records only the hex group ID
(e.g. `0x0009`, `0x0019`) — it does **not** read or log the element content, value
representation, or byte length of private elements.

*Why this matters:* Several high-risk vendor private groups are known to embed PS3.15
PHI (specifically `PatientID` or `PatientName`) in plain-text form:

| Vendor | Private Group | Known PHI Risk |
|--------|---------------|----------------|
| GE Healthcare | `0x0009` | `PatientID`, `PatientName` in plain text |
| Siemens Healthineers | `0x0019` | `PatientID`, accession identifiers |
| Siemens Healthineers | `0x0021` | Study and series PHI identifiers |

*Why non-blocking is correct:* Blocking on any private tag presence would produce an
unacceptable false-positive rate. Private tags are used by all major scanner vendors
for legitimate operational data (shim currents, acquisition parameters, coil positions).
Hard-blocking on them would prevent forwarding the majority of real-world studies.

*Admin guidance:* When the assurance gate logs a private tag warning for one of the
high-risk groups listed above, an admin **SHOULD** inspect the raw file using
`dcmdump` before approving the study for forwarding:

```bash
dcmdump <sop_instance.dcm> | grep -E "(0009|0019|0021),"
```

If PHI is found in a private element, the study should remain blocked and the
upstream PACS or anonymisation profile should be corrected to remove the private block
(`ds.remove_private_tags()` in the anonymisation profile resolves this).

*Production compliance requirement:* This limitation **MUST** be cited explicitly in
any production compliance attestation for this platform. Acceptable mitigations
include: (a) a vendor-specific private tag allow-list reviewed by a clinical
informatics officer, or (b) a manual review step before each forwarding approval for
studies with warnings on high-risk groups.

---

## 9. Demo Reset

**Always run `make demo-reset` before deploying a new pipeline version.**

```bash
make demo-reset
```

This destroys all Docker volumes (database data, MinIO objects, Valkey queues) and
brings the full stack back up. Allow 90 seconds for all services to reach healthy status.

After reset, re-run Section 3 (Pre-Demo Smoke Test) before starting the demo.
