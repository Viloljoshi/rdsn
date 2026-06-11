# Edge CLI — Run It Locally (upload → anonymise → get AI result)

A step-by-step walkthrough for **your machine**: run the central platform in Docker,

run the **edge node + CLI on the host**, then bulk-upload a folder of DICOM, anonymise
it **locally**, forward only de-identified data to central, and get the re-identified
AI result delivered back to a local PACS — all driven from the CLI.

> **Mental model.** Central runs in Docker (`make up`). The **edge** runs on your host
> (`uv run …`) so the CLI can read folders directly. PHI is anonymised + vaulted on the
> edge; only de-identified studies cross to central. Central routes to the AI vendor
> simulator; the edge polls for the result, re-identifies it with its **local** vault,
> and delivers it to the PACS simulator.

```
host: radiantshield CLI ─► edge daemon ─ anonymise+vault(PHI) ─► localhost:8000 (gateway)
                                                                      │ route → ai-vendor-sim
        local PACS (pacs-sim :11113) ◄─ re-identify ◄─ poll ◄────────┘ result (de-identified)
```

Prerequisites: Docker Desktop running, `uv` installed (`~/.local/bin/uv`), repo at
`/Users/bigstep/Desktop/radiant-shield`, and a `.env` (you already have one).

---

## Part 1 — One-time central setup for the edge

The edge endpoints (`/edge/*`), the `edge_id` result guard, and two new tables/columns
were added by this feature, so the running containers must be rebuilt and two settings
added.

### 1a. Add the edge secrets to `.env`

Append these to `/Users/bigstep/Desktop/radiant-shield/.env` (the gateway reads them; the
edge will use the same enroll secret). Fresh values were generated for you:

```dotenv
# ── Edge enrollment (gateway) ──
EDGE_JWT_SECRET=4c03e5c84b24cca8e3b35dbcbd20e411ff671c4a683878cb94248ea04546ff86
EDGE_ENROLL_SECRET=f186cfd2979d19cbf7df51624783c46c011764e04aca4b41
```

> `EDGE_JWT_SECRET` must be **different** from `JWT_SECRET` (that separation is what stops
> a leaked edge token from being a valid admin token). `EDGE_ENROLL_SECRET` is the
> one-time/rotatable secret the edge presents at enrollment.

### 1b. Rebuild central with a clean schema (applies migrations 008 + 009)

The simplest path recreates the DB from the updated init schema (which already includes
`edge_revocations` and the `studies.edge_id` column) and rebuilds all images:

```bash
cd /Users/bigstep/Desktop/radiant-shield
make demo-reset        # FORCE destroy (wipes volumes) + rebuild + up
```

> Prefer to keep existing data? Instead run `docker compose up -d --build gateway dicom-scp`
> and apply the two migrations to the live DB:
>
> ```bash
> docker compose exec -T db-ledger psql -U ledger_user alias_ledger \
>   < infra/postgres/ledger/migrations/008_edge_revocation.sql
> docker compose exec -T db-ledger psql -U ledger_user alias_ledger \
>   < infra/postgres/ledger/migrations/009_edge_origin.sql
> ```

### 1c. Start the demo clients (AI vendor + local PACS)

These are opt-in. The AI vendor simulator processes forwarded studies; the PACS simulator
is the **local PACS** the edge delivers re-identified results to.

```bash
docker compose --profile pacs_simulator up -d
```

Sanity check everything is healthy:

```bash
curl -s localhost:8000/health/ready          # gateway → {"status":"ok",...}
curl -s -o /dev/null -w "%{http_code}\n" localhost:3003   # ai-vendor-sim UI → 200
curl -s -o /dev/null -w "%{http_code}\n" localhost:3002   # pacs-sim UI → 200
```

---

## Part 2 — Configure routing so results come back

For central to send your study to the AI vendor (and the result to return), create **one
destination** and **one routing rule**. Easiest in the dashboard at
**http://localhost:3001** (login `admin` / `admin`):

1. **AI Routing → Destinations → New**
   - Protocol: **DICOM C-STORE**
   - AE Title: `AI_VENDOR` · Host: `ai-vendor-simulator` · Port: `11115`
   - Enable it. _(Docker-internal host works because `ALLOW_INTERNAL_DESTINATIONS=true`.)_
2. **AI Routing → Routing Rules → New**
   - Condition: **Modality is** `MR` (match whatever modality your test files are)
   - Destination: the one you just created
   - **Result return: enabled** (so the result comes back)
   - Save with priority 1.

> Don't have routing configured? The edge will still ingest, anonymise, vault, and forward
> — the study just stops at `anonymised` on central with no AI result.

---

## Part 3 — Run the edge node on your host

The edge is a host process (not in Docker) so it can read your DICOM folders directly and
reach the local PACS. Open a terminal at the repo root.

### 3a. Point the edge at central + a local working dir

Use a dedicated data dir so the edge's vault/state/key live in one place:

```bash
cd /Users/bigstep/Desktop/radiant-shield
export PATH="$HOME/.local/bin:$PATH"
mkdir -p ~/radiantshield-edge/staging

# Edge configuration (env vars override the repo .env for this process)
export CENTRAL_URL=http://localhost:8000
export ORG_ID=demo-org
export ENROLL_SECRET=f186cfd2979d19cbf7df51624783c46c011764e04aca4b41   # = EDGE_ENROLL_SECRET
export VAULT_DB_PATH=$HOME/radiantshield-edge/edge_vault.db
export STATE_DB_PATH=$HOME/radiantshield-edge/edge_state.db
export STAGING_DIR=$HOME/radiantshield-edge/staging
export EDGE_KEY_PATH=$HOME/radiantshield-edge/edge_master.key
export CONTROL_SOCKET_PATH=$HOME/radiantshield-edge/edge.sock

# Where re-identified AI results are delivered (the PACS simulator's inbound SCP)
export LOCAL_PACS_PROTOCOL=cstore
export LOCAL_PACS_AE=PACS_SIM
export LOCAL_PACS_HOST=localhost
export LOCAL_PACS_PORT=11113
```

### 3b. Enroll (generates the local master key — never sent to central)

```bash
uv run radiantshield enroll
# → enrolled: edge_id=… org=demo-org key=…/edge_master.key
```

This stores the edge token + an `edge_enrollment.json` next to your state DB and creates
the AES master key at `EDGE_KEY_PATH` (0600). **Back this key up** — without it, results can
never be re-identified.

### 3c. Start the edge daemon (leave this terminal running)

```bash
uv run radiantshield-agent
# → "edge daemon started" ; it now runs the forward + poll loops and the control socket
```

---

## Part 4 — Bulk upload + anonymise via the CLI

In a **second** terminal (re-export the same env vars, or just `CONTROL_SOCKET_PATH`,
since `ingest`/`status` only need to reach the daemon socket):

```bash
cd /Users/bigstep/Desktop/radiant-shield
export PATH="$HOME/.local/bin:$PATH"
export CONTROL_SOCKET_PATH=$HOME/radiantshield-edge/edge.sock

uv run radiantshield ingest /path/to/your/dicom/folder --recursive
# → ingested N studies / M files (skipped …, failed …, files skipped …)

uv run radiantshield status
# pending / anonymising / anonymised / forwarding / forwarded / result_pending /
# delivered / failed   counts
```

**No DICOM handy?** Grab dcm4che's public test data:

```bash
VERSION=5.33.1
curl -L -o /tmp/dcm4che.zip \
  https://github.com/dcm4che/dcm4che/releases/download/${VERSION}/dcm4che-${VERSION}-bin.zip
unzip -o /tmp/dcm4che.zip "dcm4che-${VERSION}/etc/testdata/*" -d /tmp/dcmtest
uv run radiantshield ingest /tmp/dcmtest --recursive
```

What happens on `ingest`: the daemon scans the folder, groups files by study, **anonymises
each locally**, **vaults the PHI locally** (encrypted), runs a strict PHI gate, and stages
the de-identified files. The forward loop then POSTs them to central and the study moves
`anonymised → forwarding → forwarded`.

> **No local files — PACS push instead?** If the admin is connected to a hospital PACS and
> has no folder to point at, enable the inbound **C-STORE SCP** so the PACS auto-forwards
> studies to the edge (they then flow through this same pipeline, no `ingest` command
> needed). On the host: `export SCP_ENABLED=true SCP_BIND_HOST=127.0.0.1 SCP_PORT=11116
> ALLOWED_CALLING_AES=PACS_SIM`, restart `radiantshield-agent`, then C-STORE a study to
> `127.0.0.1:11116` (e.g. via `storescu` or the pacs_simulator). Use a port **other than**
> 11115 locally — the AI-vendor sim already binds 11115. `radiantshield status` then shows
> an `scp` block. See `docs/edge/README.md` → *PACS push ingest* for the mandatory
> firewall ACL and security notes.

---

## Part 5 — Watch the AI round-trip + get the result

Once forwarded, central routes to the AI vendor sim, which returns a Structured Report.
The edge polls, re-identifies locally, and delivers to the PACS simulator.

- **Edge status** progresses to `delivered`:
  ```bash
  uv run radiantshield status      # forwarded → result_pending → delivered
  ```
- **Central dashboard** (http://localhost:3001 → Studies): the study shows as edge-origin,
  flows through `forwarding → forwarded → ai_result_available → ai_result_delivered`.
- **PACS simulator** (http://localhost:3002): the re-identified result SR appears in the
  worklist — with the **real** patient identity restored (re-identification happened on the
  edge, not central).

---

## Verifying the privacy guarantees

- **Central holds no PHI.** In the dashboard, central only ever shows the alias UUID — never
  the real patient name or StudyInstanceUID. There is no `alias_mappings` row for edge studies.
- **PHI is only on the edge.** It lives encrypted in `~/radiantshield-edge/edge_vault.db`,
  decryptable only with `edge_master.key`.
- **Outbound-only.** The edge opens no inbound ports; it polls central for results.

---

## Troubleshooting

| Symptom                                    | Fix                                                                                                         |
| ------------------------------------------ | ----------------------------------------------------------------------------------------------------------- |
| `enroll` → 404                             | `EDGE_JWT_SECRET`/`EDGE_ENROLL_SECRET` not set on the gateway → add to `.env`, rebuild gateway.             |
| `enroll` → 401                             | `ENROLL_SECRET` (edge) ≠ `EDGE_ENROLL_SECRET` (gateway).                                                    |
| `ingest`/`status` → "daemon not reachable" | The `radiantshield-agent` daemon isn't running, or `CONTROL_SOCKET_PATH` differs between the two terminals. |
| Study stuck at `anonymised`                | No matching routing rule on central (Part 2), or central was rebuilt without the edge code.                 |
| Study stuck at `forwarded`                 | AI vendor sim not running (`--profile pacs_simulator up`), or the destination host/port is wrong.           |
| Result never `delivered`                   | Local PACS unreachable — check `LOCAL_PACS_*` and that the PACS sim is up on 11113.                         |
| `column edge_id does not exist`            | Migration 009 not applied → run it (Part 1b) or `make demo-reset`.                                          |

---

## Quick reference

```bash
# Central (Docker)
make demo-reset                                   # clean rebuild incl. edge schema
docker compose --profile pacs_simulator up -d     # AI vendor + local PACS

# Edge (host) — terminal 1
uv run radiantshield enroll
uv run radiantshield-agent

# Edge (host) — terminal 2
uv run radiantshield ingest /path/to/dicom --recursive
uv run radiantshield status
```

> **Production note.** On a real client server you don't export env by hand — you run
> `scripts/install-edge.sh` (native `uv` install + systemd service) and edit
> `/var/lib/radiantshield-edge/edge.env`. See `docs/edge/README.md`. This file is the
> local single-machine demo where central runs in Docker and the edge runs on the host.

```

```
