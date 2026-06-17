# RadiantShield — The Whole Pipeline (Horos → AI → back to Horos)

A plain-English walkthrough of what happens to a study from the moment you send
it out of Horos to the moment the AI's report lands back in Horos — and where the
"edge" CLI fits in.

> **One sentence:** Horos pushes a study to the RadiantShield edge; the edge
> anonymises it locally, sends the anonymised copy to the AI, gets the AI's
> result back, re-attaches the real patient identity from its local vault, and
> sends the finished result back into Horos. **Raw patient data never leaves the
> hospital.**

---

## The cast (who's who)

| Name | What it is | Address in this dev setup |
|------|------------|---------------------------|
| **Horos** | The PACS — sends studies out, receives results back | your Mac |
| **The edge** | `rshield agent` (the CLI) — the only thing that touches PHI | your Mac, `RS_EDGE` on `:11119` |
| **AI vendor** | The analysis service (here: the simulator) | `:11115` (DICOM), status page `:3003` |
| **Platform** | Your cloud dashboard — sees **anonymised** data + status only | `localhost:8000` / dashboard `:3001` |
| **Local PHI vault** | Encrypted SQLite ledger on the edge box | `~/.radiantshield/ledger.db` |

---

## The flow, step by step

```
 ┌─────────┐  1. C-STORE (push)      ┌──────────────────────────────┐
 │  HOROS  │ ──────────────────────► │   THE EDGE  (rshield agent)  │
 │  (PACS) │     study (with PHI)    │   listening on RS_EDGE:11119 │
 └─────────┘                         └──────────────┬───────────────┘
      ▲                                              │ 2. anonymise locally
      │                                              │    + save PHI → encrypted
      │                                              │      ledger (alias ↔ PHI)
      │                                              │ 3. upload PHI-FREE copy
      │                                              │      + status → platform
      │                                              │ 4. forward anonymised study
      │                                              ▼      to the AI vendor
      │                               ┌──────────────────────────────┐
      │                               │   AI VENDOR  (:11115)         │
      │                               │   analyses → builds a report  │
      │                               │   (DICOM SR) carrying the     │
      │                               │   anonymised study UID        │
      │                               └──────────────┬───────────────┘
      │                                              │ 5. C-STORE the SR result
      │                                              ▼     back to the edge
      │                               ┌──────────────────────────────┐
      │   7. C-STORE the              │   THE EDGE receives the SR    │
      │      re-identified            │   6. look up the alias in the │
      └────── result into Horos ◄──── │      local ledger → recover   │
                                      │      the real patient → re-   │
                                      │      attach identity to the SR│
                                      └──────────────────────────────┘
```

1. **Send (Horos → edge).** Horos pushes the study to the edge over DICOM C-STORE
   (either you drag-send, or an auto-routing rule fires automatically).
2. **Anonymise (on the edge).** The edge strips all PHI per the active profile and
   stores the `alias → real-PHI` mapping in its **local encrypted ledger**. The
   real patient identity never leaves this box.
3. **Report up (edge → platform).** Only the **anonymised** study + a status event
   go to the cloud, so the dashboard shows the study moving through the pipeline.
4. **Forward to AI (edge → AI).** The edge sends the **anonymised** study to the AI
   vendor.
5. **AI returns a result (AI → edge).** The AI analyses it and C-STOREs a result
   (a DICOM Structured Report) **back to the edge**, carrying the anonymised study
   UID so it can be matched.
6. **Re-identify (on the edge).** The edge looks up that anonymised UID in its
   local ledger, recovers the real patient identity, and re-attaches it to the
   result. **This can only happen on the edge** — it's the only place with the
   vault and the key.
7. **Return (edge → Horos).** The edge C-STOREs the finished, re-identified result
   into Horos, where it appears attached to the original patient.

---

## What you set up in Horos (two one-time things)

### A. Send studies TO the edge  (Horos → edge)
Add the edge as a DICOM destination, then send to it.

1. **Horos → Preferences → Locations** → add a node:
   - **AE Title:** `RS_EDGE`
   - **Address:** `localhost`  *(the edge box's IP in production)*
   - **Port:** `11119`
   - Click **Verify** → should be green ✓
2. Send a study: select it → **Send** → choose **`RS_EDGE`** → **Send**.
   *(Or set an auto-routing rule so every new study goes there automatically.)*

### B. Receive results back FROM the edge  (edge → Horos)
Horos must be **listening** so the edge can push the result back.

1. **Horos → Preferences → Listener**:
   - **Enable** the DICOM listener.
   - **AE Title:** `HOROS`
   - **Port:** `11114`  *(a free port — 11112/11113/11115/11119 are already in use here)*
2. That's it. The edge config already points return-to-PACS at `HOROS @ localhost:11114`.

> If you choose a different AE/port in Horos, tell us and we'll match the edge
> config (`pacs_ae` / `pacs_port` in `~/.radiantshield/config.toml`).

---

## How to know it worked

| Where | What you'll see |
|-------|-----------------|
| **Edge agent log** | `Forwarded anonymised study … to AI` → `AI result … re-identified → PACS` |
| **AI status page** (`localhost:3003`) | the study listed as `sr_sent` |
| **Platform dashboard** | the study as **Anonymised** (PHI fields blank) |
| **Horos** | a new **SR / report** object attached to the original patient |

---

## The one rule that makes it safe

**Raw PHI only ever exists inside the hospital** — on the PACS and on the edge box.
Everything that leaves the hospital (to the platform, to the AI) is **anonymised**.
The `alias → real patient` mapping lives **only** in the edge's encrypted ledger,
and the encryption key is generated on the edge and never leaves it — so not even
the platform or the RadiantShield team can re-identify a patient. Re-identification
happens **only** on the edge, at the last step, just before the result goes back
into Horos.
