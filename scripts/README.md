# scripts/

## `roundtrip_test.py` — full DICOM round-trip test ("fake Intelerad")

Sends a study into the running platform and verifies the **whole circle**:

```
send study in → anonymise → forward to AI vendor sim → AI returns SR
→ re-identify → C-STORE pushed back to this script → verify PatientName
```

The script plays the role Intelerad plays in production: it C-STOREs a study in
**and** runs its own C-STORE SCP listener to catch the re-identified result pushed
back. The **AI vendor simulator is not re-created** — it must be running; the script
just configures it as the forward destination and watches the result return.

### Prerequisites

1. **Stack + simulators running:**
   ```bash
   make up
   docker compose --profile pacs_simulator up -d
   ```
2. **Allow internal destinations (required).** The AI sim host (`ai-vendor-simulator`)
   and the host listener (`host.docker.internal`) are "internal" hosts the gateway's
   SSRF check rejects by default. In `.env`:
   ```
   ALLOW_INTERNAL_DESTINATIONS=true
   ```
   then restart the affected services:
   ```bash
   docker compose up -d gateway forward-engine result-engine
   ```
3. **Host Python deps** (the script runs on the host, not in a container, so the
   return C-STORE can reach its listener):
   ```bash
   pip install pydicom pynetdicom requests
   ```
4. A **sample `.dcm`** with a real `PatientName`.

### Run

```bash
python scripts/roundtrip_test.py --file /path/to/study.dcm
```

Multi-file study, or lighter run:
```bash
python scripts/roundtrip_test.py --file a.dcm --file b.dcm
python scripts/roundtrip_test.py --file s.dcm --no-return-listener   # verify re-id only
python scripts/roundtrip_test.py --file s.dcm --keep-config          # leave dest/rule
```

Options: `--gateway` (default `http://localhost:8000`), `--username`/`--password`
(default `admin`/`admin`), `--ai-timeout` (default 120s), `--no-return-listener`,
`--keep-config`.

### What it does

1. Prechecks the gateway and the AI vendor simulator (`localhost:3003`) are up.
2. Logs in (`POST /auth/token`).
3. Starts a local C-STORE SCP listener on port **11120** (AE `TEST_PACS`).
4. Creates a `cstore` **destination** → `ai-vendor-simulator:11115` (idempotent).
5. Creates a catch-all **routing rule** with `result_return_ae_override` pointing the
   re-identified result back at the listener (`host.docker.internal:11120`).
6. C-STOREs the study into the platform SCP (`DICOM_SCP@localhost:11112`).
7. Polls the study through every status and prints each transition.
8. Verifies the listener received the re-identified study and the **PatientName
   matches the input** → **PASS**.
9. Cleans up the test destination/rule (unless `--keep-config`).

### Outcomes

- **✅ FULL CIRCLE** — re-identified study returned to the listener with the original
  PatientName.
- **⚠️ PARTIAL** — re-identification succeeded server-side (status reached
  `ai_completed` / `ai_result_*`) but the push-back didn't reach the listener within
  the timeout. Usually the Docker→host return leg (`host.docker.internal`,
  `ALLOW_INTERNAL_DESTINATIONS`, or a host firewall). The core pipeline still works.
- **✗ FAILED / TIMEOUT** — check `make logs service=forward-engine` and
  `make logs service=result-engine`.

### Notes

- **macOS (Docker Desktop):** `host.docker.internal` works out of the box. **Linux:**
  containers may need `--add-host=host.docker.internal:host-gateway` (already set on
  many compose setups); if the return leg times out, that's the first thing to check.
- Watch it live: the AI vendor simulator UI at `http://localhost:3003`, and the
  dashboard study-detail page at `http://localhost:3001`.
