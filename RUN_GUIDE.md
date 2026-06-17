# RadiantShield — Run Guide

How to start the whole RadiantShield platform (the website/dashboard, all the
background services, the databases, and storage) on your own machine.

Everything runs inside Docker containers, so the **only tool you need is Docker**.
You do *not* need Python, `uv`, or Node installed to run it.

> **Where to run commands:** all commands below are run from the project folder:
> `/Users/bigstep/Desktop/Projects/HealthCare production/radiant-shield`

---

## The 6 Steps

### Step 1 — Create your settings file (`.env`)

The platform reads all its passwords and keys from a file called `.env`.
Make your own copy from the provided template:

```bash
cp .env.example .env
```

> ✅ **Already done for you.**

---

### Step 2 — Fill in the 5 secret values

Five values must be filled in with freshly generated secrets (everything else in
`.env` already has working defaults). These are the JWT login secret, two
encryption keys, and the two demo-user password hashes.

```bash
# JWT login secret
echo "JWT_SECRET=$(openssl rand -hex 32)"

# Two encryption keys (PHI vault + saved vendor credentials)
echo "LEDGER_ORG_KEY_DEMO_ORG=$(python3 -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())')"
echo "CREDENTIALS_ENCRYPTION_KEY=$(python3 -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())')"

# Password hashes for the two demo logins (admin / readonly)
docker run --rm python:3.12-slim-bookworm sh -c \
  "pip install -q 'pwdlib[argon2]' && python -c \"from pwdlib import PasswordHash; ph=PasswordHash.recommended(); print('AUTH_ADMIN_PASSWORD_HASH='+ph.hash('admin')); print('AUTH_READONLY_PASSWORD_HASH='+ph.hash('readonly'))\""
```

Paste each line of output into the matching variable in `.env`.

> ✅ **Already done for you.**

> ⚠️ **Important gotcha (already handled):** the password hashes contain `$`
> characters. Docker Compose treats `$` as a special character, so each `$` in
> the two `AUTH_*_PASSWORD_HASH` values **must be doubled to `$$`** in `.env`.
> That is why those two lines look like `$$argon2id$$v=19$$…` — this is correct,
> not a typo. (The project's own `.env.example`/runbook instructions miss this;
> pasting the raw hash would silently break login.)

---

### Step 3 — Start everything

This builds and starts all containers: the website, the API, every background
worker, **both databases**, file storage, and the metrics tools.

```bash
make up
```

First run takes about **3–5 minutes** while images build. Then check that
everything started up healthy:

```bash
docker compose ps
```

Wait up to ~90 seconds for the two databases to report `healthy`.

> 💡 Make sure Docker Desktop has at least **4 GB RAM / 2 CPUs**
> (Docker Desktop → Settings → Resources).

---

### Step 4 — Open the website

Open the dashboard in your browser:

**http://localhost:3001** — log in with **`admin` / `admin`**

(See the full table below for every other URL and its login.)

---

### Step 5 — (Optional) Start the demo clients

The two demo simulators (a pretend hospital that uploads scans, and a pretend AI
vendor) are **not** started by `make up`. Start them only if you want to see the
full upload → anonymise → AI → return pipeline:

```bash
docker compose --profile pacs_simulator up -d --build
```

---

### Step 6 — Stop or reset

```bash
make down          # Stop everything, but KEEP all data
make destroy       # Stop everything and DELETE all data (asks to confirm)
make demo-reset    # Wipe everything and start fresh (clean slate)
```

---

## All URLs — login details & what each one is for

### Main things you'll use

| URL | Login | What it is (in plain terms) |
|-----|-------|------------------------------|
| **http://localhost:3001** | `admin` / `admin`  *(or)*  `readonly` / `readonly` | **The main website / dashboard.** This is the operator screen where you watch studies move through the pipeline, manage AI routing rules, view the audit trail, and configure settings. `admin` can change things; `readonly` can only look. |
| **http://localhost:8000/docs** | No login page (it's the engine behind the website) | **The API / "engine room."** The dashboard talks to this behind the scenes. `/docs` is an auto-generated, clickable list of every API command. Handy for testing, not needed for normal use. |

### Demo clients (only running if you did Step 5)

| URL | Login | What it is (in plain terms) |
|-----|-------|------------------------------|
| **http://localhost:3002** | No login screen — it signs in to the platform automatically as `admin` | **The pretend hospital (PACS simulator).** Drag-and-drop medical scans here to feed them into RadiantShield, then watch them get anonymised. This is how a hospital would send studies in. |
| **http://localhost:3003** | No login | **The pretend AI vendor.** Acts as an outside AI service: it receives the anonymised scan and sends back a mock "result" report, so you can see the full round-trip. |

### Behind-the-scenes tools (handy for debugging, not for everyday use)

| URL | Login | What it is (in plain terms) |
|-----|-------|------------------------------|
| **http://localhost:9001** | `minioadmin` / `minioadmin_changeme` | **File storage browser (MinIO).** A web file-explorer for the actual scan files. Three buckets: `originals` (as received), `anonymised` (identity removed), `processed` (restored results). |
| **http://localhost:3000** | `admin` / `grafana_password_changeme` | **Charts & graphs (Grafana).** Pretty dashboards showing system health and processing metrics over time. |
| **http://localhost:9090** | No login | **Raw metrics (Prometheus).** The data source that feeds Grafana — collects numbers like request counts and timings from every service. Mostly for engineers. |

### Network ports (not websites — nothing to open in a browser)

| Port | What it is (in plain terms) |
|------|------------------------------|
| **11112** | **DICOM intake (C-STORE).** The "front door" where hospital scanner systems push studies in using the standard medical-imaging network protocol. |
| **9000** | **File storage data port (MinIO S3 API).** The actual storage connection the services use to read/write files. The browser version is port 9001 above. |
| **11113** | **Results inbox for the pretend hospital** (only with Step 5). Where finished, re-identified results are delivered back. |
| **11115** | **Scan inbox for the pretend AI vendor** (only with Step 5). Where the anonymised scan is sent for "AI analysis." |

---

## Login details — quick reference

| System | Username | Password |
|--------|----------|----------|
| Dashboard (admin) | `admin` | `admin` |
| Dashboard (read-only) | `readonly` | `readonly` |
| MinIO file storage | `minioadmin` | `minioadmin_changeme` |
| Grafana charts | `admin` | `grafana_password_changeme` |

> These are **demo passwords** from the default settings file. Change them before
> any real or shared deployment. The dashboard passwords come from the Argon2
> hashes generated in Step 2; the MinIO/Grafana passwords are plain values in
> `.env` (`MINIO_ROOT_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`).

---

## If something doesn't work

- **Can't log in to the dashboard?** Check that the two `AUTH_*_PASSWORD_HASH`
  lines in `.env` use doubled `$$` (see the gotcha in Step 2).
- **A service isn't `healthy`?** Re-run `docker compose ps`, and view its logs
  with `make logs service=<name>` (e.g. `make logs service=gateway`).
- **Want a totally clean start?** `make demo-reset`.

Full reference: [docs/demo/DEMO_RUNBOOK.md](docs/demo/DEMO_RUNBOOK.md).
