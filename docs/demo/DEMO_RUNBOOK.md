# RadiantShield — Client Demo Runbook

**Audience:** Hospital PACS technical team + non-technical executive  
**Duration:** ~20 minutes  
**Outcome:** Audience sees a real DICOM file travel from PACS simulator → anonymisation → dashboard → restore, with live pipeline status transitions and an audit trail.

> **IMPORTANT:** Run the Pre-Demo Smoke Test (Section 3) before every live demo session.
> Never skip it. A failed smoke test on stage is worse than a postponed demo.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Setup](#2-setup)
3. [Pre-Demo Smoke Test](#3-pre-demo-smoke-test)
4. [Demo Script](#4-demo-script)
   - [4a. PACS Team Segment](#4a-pacs-team-segment)
   - [4b. Executive Segment](#4b-executive-segment)
5. [SHA-256 Presenter Brief](#5-sha-256-presenter-brief)
6. [Troubleshooting](#6-troubleshooting)
7. [Demo Reset](#7-demo-reset)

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

Follow `docs/demo/README.md` to download a test DICOM file with a `PatientName` tag.
Save it as `sample.dcm` in the project root for the commands below to work as written.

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
storescu -c DICOM_SCP@localhost:11112 sample.dcm
```

Expected exit code: `0`

### 3.5 Confirm study row created

Wait 3 seconds, then:

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/studies | jq '.studies[0]'
```

Expected: a JSON object with `"status": "receiving"`, `"received"`, or `"anonymising"`. The study enters `receiving` as soon as the first file lands; it advances to `received` when the DICOM association closes.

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

The download endpoint now streams a ZIP archive containing all anonymised DICOM files in the study.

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

### 3.8 PHI-diff verification (money shot)

```bash
# Use the first anonymised .dcm file from the extracted ZIP
ANON_FILE=$(ls anonymised_files/*.dcm | head -1)

echo "=== ORIGINAL: PatientName ==="
dcmdump sample.dcm | grep -i PatientName

echo ""
echo "=== ANONYMISED: PatientName ==="
dcmdump "$ANON_FILE" | grep -i PatientName
```

Expected:
- Original: shows a name value (e.g., `[Test^Patient^Name]`)
- Anonymised: **no output** (tag was removed) or shows `[]` (empty value)

### 3.9 Restore flow

The restore endpoint now accepts a **ZIP archive** of processed `.dcm` files. Re-zip the anonymised files to simulate an AI vendor returning results.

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

Expected: `2` or more (at least one `anonymised` event and one `restore_requested` event).

**All 10 checks pass? You are ready for the demo.**

---

## 4. Demo Script

### 4a. PACS Team Segment

*Audience: DICOM/PACS engineers. They care about the protocol, the data path, and the PHI handling.*

**[Presenter says]:** "Let me show you the DICOM ingest path first. I'll simulate a PACS
system sending a file via C-STORE — the same protocol your modality uses."

**[Type]:**
```bash
storescu -c DICOM_SCP@localhost:11112 sample.dcm
```

**[Presenter says]:** "The SCP accepted the file with a C-STORE Response Success (0x0000).
You can see it in the MinIO console — our internal S3-compatible store."

Open: http://localhost:9001 (MinIO console, default credentials: `minioadmin` / from `.env`)

Navigate to the `originals` bucket. Show the file by its StudyInstanceUID path.

**[Presenter says]:** "The raw DICOM file is stored untouched in the originals bucket.
The Anonymisation Engine picks it up within seconds."

Switch to the Admin Dashboard at http://localhost:3001. Log in as `admin`.

**[Presenter says]:** "Watch the status column — it transitions in real time as the
anonymisation worker processes the file."

Point at the status badge cycling: `receiving` → `received` → `anonymising` → `anonymised`.

**[Presenter says]:** "Now for the important part. Let me show you the PHI difference
between the original and the anonymised file."

**[Type in terminal]:**
```bash
# The download now returns a ZIP — extract the first .dcm file
ANON_FILE=$(ls anonymised_files/*.dcm 2>/dev/null | head -1)

echo "=== ORIGINAL ==="
dcmdump sample.dcm | grep -i PatientName

echo ""
echo "=== ANONYMISED ==="
dcmdump "$ANON_FILE" | grep -i PatientName
```

**[Presenter says]:** "The original contains the patient's name. The anonymised version
has that tag removed — along with 35 other PHI tags defined in DICOM PS 3.15 Annex E.
The Study Instance UID is replaced with a new alias, not deleted, so study-level
correlation is preserved across series. The original UID-to-alias mapping is encrypted
with AES-256-GCM and stored only in our Secure Ledger — it never appears in API responses
or logs."

---

### 4b. Executive Segment

*Audience: non-technical executive. They care about compliance, workflow, and the audit trail.*

**[Presenter says]:** "Let me show you the admin dashboard. This is what your compliance
officer would see."

Open: http://localhost:3001 — log in as `admin`.

**[Presenter says]:** "Every study that passes through the platform appears here with a
real-time pipeline status. The compliance badges — HIPAA, SOC 2 ready — reflect the
controls we just demonstrated: PHI is never stored in plaintext, every action is logged."

Click on a study row to open the detail view.

**[Presenter says]:** "From here your team can download the anonymised file to send to
an AI vendor, or upload a processed result to restore the PHI before returning to your
PACS. Let me demo the restore flow."

Click **Download Anonymised**. Show the ZIP file saves to disk. The ZIP contains all individual DICOM files from the study.

**[Presenter says]:** "Now I'll upload the processed file. In production this would be
the AI vendor's output — returned as a ZIP archive through a secure transfer. For this
demo I'm re-uploading the anonymised ZIP to demonstrate the restore mechanism."

Click **Upload Processed File**, select the downloaded `study_<alias>.zip`.

Watch status: `anonymised` → `restoring` → `restored`.

**[Presenter says]:** "The restore engine re-injects the original PHI tags, logs a
SHA-256 checksum for both files, and writes the restored DICOM back to our object store.
Your PACS team can then pull it via DICOM SCU — that outbound push is a production
feature outside demo scope, but the REST download is available here."

Scroll down to the Audit Log section of the dashboard.

**[Presenter says]:** "Every event — anonymisation, download, restore — is logged with
a timestamp, the organisation ID, and the action. This is your HIPAA audit trail.
The log is append-only: no service can overwrite or delete entries."

---

## 5. SHA-256 Presenter Brief

When the restore step completes, the platform logs two study-level manifest checksums:
- `sha256_original`: SHA-256 over a sorted list of `(sop_uid, file_sha256)` pairs for all original DICOM files received by the SCP
- `sha256_restored`: SHA-256 over a sorted list of `(entry_name, file_sha256)` pairs for all restored DICOM files

**These values will differ.** The restored files have more bytes because PHI tags were
re-injected. This is **expected and correct** — it proves the PHI was actually added
back. Both checksums are logged for auditability, not equality comparison.

For multi-file studies, these checksums cover the entire study — not a single file. They
can be used to verify that all files in the study were processed without truncation.

If the audience asks: *"Why don't the checksums match?"*  
Answer: *"They're not meant to. The original files had PHI stripped and UIDs replaced.
The restored files have those values re-injected from our encrypted ledger. The two
checksums together prove that both transformations happened and that we can account for
every file at every stage of the pipeline."*

---

## 6. Troubleshooting

### storescu fails with "Connection refused"

```bash
# Check that the DICOM SCP container is running
docker compose ps dicom-scp

# Check logs
docker compose logs dicom-scp --tail=20

# Verify port binding
lsof -i :11112
```

Common cause: `dicom-scp` failed its healthcheck (database or Valkey not ready).
Solution: `make down && make up` and wait for all services to be healthy.

### Study stays at "receiving" or "received" — never transitions to "anonymising"

The Anonymisation Engine is not picking up the job.

```bash
docker compose logs anon-engine --tail=30
```

Common causes:
- `REDIS_URL` mismatch — check env var in `.env` and in the container
- Valkey password contains special characters — must be alphanumeric only
- `anon-engine` crashed on startup (check logs for import errors or missing env vars)

### Dashboard is blank / shows "Failed to load"

```bash
# Check CORS — gateway must allow http://localhost:3001
curl -s -H "Origin: http://localhost:3001" \
  -H "Access-Control-Request-Method: GET" \
  -X OPTIONS http://localhost:8000/studies \
  -v 2>&1 | grep -i "access-control"
```

If CORS headers are missing, check `FRONTEND_ORIGIN=http://localhost:3001` in `.env`.

```bash
# Check that NEXT_PUBLIC_API_URL is set correctly in the dashboard container
docker compose exec dashboard env | grep NEXT_PUBLIC
```

If missing: rebuild the dashboard image (`make up` rebuilds on change).

### Gateway returns 502 on /audit-events

The audit-log service is not ready.

```bash
docker compose logs audit-log --tail=20
docker compose ps audit-log
```

Solution: `docker compose restart audit-log`

### Status stuck at "restoring"

The Restore Engine is not completing the job.

```bash
docker compose logs restore-engine --tail=30
```

Common cause: `secure-ledger` returned a 404 for the alias_id (ledger entry was not
written during anonymisation). Check `docker compose logs anon-engine` for ledger errors.

### "SWR not updating" — status doesn't change in browser

1. Open browser DevTools → Network tab
2. Confirm requests to `/studies` are being made every 5 seconds
3. Check for 401 (token expired) — log out and back in
4. Hard-refresh the page (Cmd+Shift+R / Ctrl+Shift+R)

---

## 7. Known Limitations (Demo Scope)

These are intentional demo-scope trade-offs, not bugs.

**Multi-association fragmented sends:** If a PACS sends files across two separate C-STORE associations, only the files present in MinIO at the time the anonymisation engine processes the job are included. Files arriving in a second association after the first association closes may be missed. Mitigation: the 5-minute timer fallback ensures the study is eventually queued, but files from the second association are included only if the engine hasn't started yet. For demo purposes, always send all files in a single `storescu` call.

**Partial-abort recovery:** If a PACS aborts a transfer mid-stream (sends 50 of 300 files, then aborts), the study is queued with only the 50 received files. The at-most-once guard prevents re-queuing when the PACS reconnects. For demo purposes, use a PACS that completes associations cleanly.

**SSRF risk in `POST /deliver`:** The `destination_host` and `destination_port` fields in the deliver endpoint are user-controlled. Do not expose the gateway (port 3001/8000) to untrusted networks. In production, restrict to a PACS destination allowlist.

**Unauthenticated C-STORE on port 11112:** Any host that can reach port 11112 can send DICOM files. Port 11112 should not be exposed to the public internet. The Docker bridge network provides isolation in local demo deployments.

**Pre-deploy drain for in-flight queue jobs:** If you upgrade from the old single-file pipeline to the study-level pipeline while jobs are in the queue, in-flight `anon_jobs` entries with the old `s3_key` payload will fail. Run `make demo-reset` before deploying updated images to avoid this.

---

## 8. Demo Reset

**Always run `make demo-reset` before deploying a new pipeline version.** The study-level pipeline uses a different MinIO key layout (`originals/{org}/{study}/{sop}.dcm`) from the old single-file layout (`{org}/{study}.dcm`). Studies processed before the upgrade cannot be re-downloaded via the ZIP endpoint without a data migration.

To reset the entire demo environment to a clean state between runs:

```bash
make demo-reset
```

This destroys all Docker volumes (database data, MinIO objects, Valkey queues) and
brings the full stack back up. Allow 90 seconds for all services to reach healthy status.

After reset, re-run Section 3 (Pre-Demo Smoke Test) before starting the demo again.
