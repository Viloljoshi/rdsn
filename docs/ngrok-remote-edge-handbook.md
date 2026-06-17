# Remote Horos ↔ RadiantShield Edge over ngrok — Dev Handbook

Run the edge CLI on a **separate laptop** while Horos + platform + AI live on your
Mac, connected over the public internet via ngrok.

> **Why ngrok at all:** the two machines are on different networks. Each side must
> be reachable by the other. ngrok gives each `localhost` service a public address.

---

## 📌 Current session values (overwrite after every ngrok restart)

**Mac (account #1):**

| Service | URL | → local |
|---|---|---|
| gateway | `https://malaceous-jermaine-nonexpediently.ngrok-free.dev` | `:8000` |
| horos   | `0.tcp.in.ngrok.io` : `12076` | `:11114` |
| ai      | `0.tcp.in.ngrok.io` : `22351` | `:11115` |

**Laptop (account #2):**

| Service | URL | → local |
|---|---|---|
| edge    | `0.tcp.in.ngrok.io` : `27383` | `:11119` |

> ⚠️ ngrok Free rotates the host/port on every restart — when that happens, redo
> Part 3b (Horos node) and Part 4 (edge config) with the new values.

---

## Topology

```
   MAC  (account #1)                              LAPTOP (account #2)
 ┌───────────────────────────┐                 ┌────────────────────────┐
 │ Horos        :11114       │◄── edge dials ──│  rshield agent :11119  │
 │ Gateway      :8000        │◄── edge dials ──│  (the edge)            │
 │ AI sim       :11115       │◄── edge dials ──│                        │
 │                           │── Horos dials ─►│  :11119 (push study)   │
 │ ngrok: 3 tunnels          │                 │  ngrok: 1 tunnel       │
 └───────────────────────────┘                 └────────────────────────┘
```

**Key rule:** ngrok Free = **1 session per account**. The Mac uses account #1 (3 tunnels);
the laptop needs a **separate ngrok account #2** (1 tunnel).

---

## Part 1 — Mac: expose 3 services (account #1)

Edit `~/Library/Application Support/ngrok/ngrok.yml` — add a `tunnels` block (keep your `authtoken`):

```yaml
version: "3"
agent:
  authtoken: <your account #1 token>
tunnels:
  gateway: { proto: http, addr: 8000 }
  horos:   { proto: tcp,  addr: 11114 }
  ai:      { proto: tcp,  addr: 11115 }
```

Start all three in one session and **leave it running**:

```bash
ngrok start --all
```

Copy the 3 forwarding URLs (also at http://127.0.0.1:4040) into the **Current
session values** box above. This run's values:

| Service | URL (this session) | Forwards to |
|---|---|---|
| gateway | `https://malaceous-jermaine-nonexpediently.ngrok-free.dev` | `localhost:8000` |
| horos   | `tcp://0.tcp.in.ngrok.io:12076` | `localhost:11114` |
| ai      | `tcp://0.tcp.in.ngrok.io:22351` | `localhost:11115` |

---

## Part 2 — Laptop: expose the edge (account #2)

On the laptop, sign in to a **second** ngrok account, then:

```bash
ngrok tcp 11119
# → Forwarding  tcp://0.tcp.in.ngrok.io:27383 -> localhost:11119
```

This session: host `0.tcp.in.ngrok.io`, port `27383`. **Leave it running.**

---

## Part 3 — Mac: Horos settings (`⌘,`) — 2 tabs

### 3a. Listener tab — so the edge can return results *to* Horos
- ✅ Activate DICOM listener
- AE Title `HOROS`
- Port `11114`

### 3b. Locations → DICOM Nodes — so Horos can push studies *to* the edge
- ➕ Add a node:
  - AE Title `RS_EDGE`
  - Address = **laptop's ngrok host** (`0.tcp.in.ngrok.io`)
  - Port = **laptop's ngrok port** (`27383`)
- Click **Verify** → must go **green** (C-ECHO through the tunnel; the edge agent must be running).

---

## Part 4 — Laptop: build + install the edge CLI

On the dashboard → **Edge Package**, fill it section by section (matches the form
on screen). **Bold** = comes from the *Current session values* box; update it
whenever ngrok rotates.

**① Site**
- **Site name:** `manas-hospital-dev` *(any label)*

**② Platform gateway URL** *(where the edge reaches the platform)*
- **`https://malaceous-jermaine-nonexpediently.ngrok-free.dev`**

**③ Hospital PACS — for return-to-PACS** *(where the edge sends results = your Mac's Horos tunnel)*
- AE Title: `HOROS`
- Host: **`0.tcp.in.ngrok.io`**
- Port: **`12076`**

**④ Edge identity**
- Edge AE title: `RS_EDGE` *(leave as-is)*
- Target OS: **the laptop's OS** (macOS / Linux / Windows)

**⑤ Anonymisation profiles to bake**
- Tick **Strict** (and any others you want); set one as the **default** *(Strict is the safe pick)*

**⑥ AI destination — optional** *(the edge forwards anonymised studies here = your Mac's AI tunnel)*
- Forward transport: **DICOM C-STORE**
- AE Title: `AI_VENDOR`
- Host: **`0.tcp.in.ngrok.io`**
- Port: **`22351`**
- Require review before forwarding: **unchecked** *(so it auto-forwards)*

Then **Generate & Download** (on the laptop).

> 🔁 Host/port in ③ and ⑥ are different ports of the **same** Mac ngrok host. If
> they don't match the *Current session values* box, the edge can't reach Horos / AI.

Install:

```bash
ZIP=$(ls -t radiantshield-edge-*.zip | head -1)
unzip -o "$ZIP" -d rshield-edge && cd rshield-edge
xattr -d com.apple.quarantine rshield 2>/dev/null || true   # macOS only
rm -rf ~/.radiantshield && mkdir -p ~/.radiantshield
cp config.toml profiles.toml token ~/.radiantshield/
./rshield doctor        # gateway / PACS / AI should all be reachable
./rshield agent start   # starts listening on :11119
```

---

## Part 5 — Test the loop

1. In Horos, send a study to the **`RS_EDGE`** node (or set an auto-route rule).
2. The laptop's `rshield agent` log shows:
   ```
   → received N file(s) from HOROS
   ✓ anonymised → uploaded PHI-free
   ✓ forwarded to AI (cstore)
   ✓ re-identified → returned to PACS
   ```
3. A new **SR report** appears in Horos on the original patient.

---

## Gotchas (read once)

- **Keep all ngrok terminals open** — closing one drops that hop.
- **Free ngrok endpoints change on restart.** After any restart, re-copy the new
  URLs and update: Horos's `RS_EDGE` node (Part 3b) + the edge config / re-download
  the package (Part 4). To stop the churn: a **reserved ngrok domain** (paid) or
  switch to **Tailscale** (stable IPs, no per-machine accounts).
- **Order matters:** start ngrok → start `rshield agent` → *then* Verify in Horos.
- **One ngrok session per account** — Mac = account #1, laptop = account #2.
- This is a **dev** setup. In a real hospital, both boxes sit on the same LAN with
  static IPs — no ngrok, no tunnels; you just register the edge once in the PACS.
