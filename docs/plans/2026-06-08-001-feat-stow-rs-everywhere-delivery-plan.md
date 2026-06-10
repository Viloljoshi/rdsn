---
date: 2026-06-08
status: completed
origin: (none — direct request: "we use DICOM C-STORE in places, add STOW-RS everywhere with a UI choice")
type: feat
---

> **Implementation note (completed 2026-06-08):** All four units shipped on branch
> `feat/stow-rs-everywhere-delivery`. One deviation from the plan: the manual deliver
> endpoint and auto-send config use **format-only** validation (protocol valid; dicomweb →
> non-empty HTTPS URL; cstore → host/port present) rather than the SSRF `_validate_endpoint`
> check. Reason: hospital PACS targets are trusted/on-prem and frequently sit on private
> IPs, and the pre-existing deliver endpoint had no SSRF check — applying one would have
> broken the "preserve C-STORE behaviour" criterion. SSRF blocking remains on the AI-vendor
> destinations path and on the routing-rule result-return override (which already had it).
> Unifying the deliver worker on the shared `send_cstore` also fixed a latent bug: it
> previously negotiated no storage presentation contexts (only Verification).

# feat: STOW-RS as a Selectable Protocol on Every DICOM Delivery Path

## Problem Frame

The platform pushes DICOM out over three egress paths. Only one of them lets the
operator choose a protocol; the other two are hard-wired to DICOM C-STORE:

| # | Path | Code | Protocol today |
|---|---|---|---|
| **A** | AI-vendor forward | `services/forward_engine/forward_engine/egress.py` (`send_dicomweb` / `send_cstore`), dispatched at `main.py:477` | ✅ Both — per destination `protocol` (`dicomweb` \| `cstore`) |
| **B** | Direct delivery to hospital PACS | `services/dicom_scp/dicom_scp/deliver.py:199` (`assoc.send_c_store`) | ❌ C-STORE only |
| **C** | AI-result return to hospital PACS | `services/result_engine/result_engine/result_ingest.py:45` (`_cstore_result`) | ❌ C-STORE only |

Sites that **send** DICOM but are out of scope (they are receivers or demo clients,
not platform egress): `services/dicom_scp/dicom_scp/handler.py` (the SCP *receiver*),
`services/pacs_simulator/app/queue.py` (demo client sending *into* the platform),
`services/ai_vendor_simulator/ai_vendor_simulator/main.py` (demo vendor).

Goal: make **DICOMweb STOW-RS** a first-class, operator-selectable alternative to
C-STORE on paths **B** and **C**, with the choice exposed in the dashboard — matching
the protocol selector that already exists for path A's destinations.

---

## Scope Boundaries

- **In scope**:
  - Extract the existing STOW-RS / C-STORE senders into a shared module so all three
    paths use one implementation.
  - Path B (direct deliver): protocol choice on the **Settings → auto-send (custom PACS)**
    config and on the manual `POST /studies/{alias_id}/deliver` request, threaded through
    the deliver job and the deliver worker.
  - Path C (result return): protocol choice on the routing-rule **result-return override**,
    threaded through `_get_delivery_target` and result delivery.
  - UI protocol selectors (C-STORE / DICOMweb STOW-RS) + a conditional STOW-RS URL field
    on the Settings auto-send card and the RuleBuilder result-return section.
  - Tests across shared, services, gateway, and dashboard.
- **Out of scope**:
  - `same_pacs` auto-send over STOW-RS. The study arrived via C-STORE and the platform
    only knows the source AE title/host/port — there is no DICOMweb base URL to POST to.
    `same_pacs` stays C-STORE; STOW-RS applies only to explicitly-configured `custom_pacs`
    destinations and result-return overrides.
  - The source-AE **fallback** in result return stays C-STORE (same reason as above —
    no URL is known for the originating node).
  - DICOMweb auth for hospital-bound STOW-RS (bearer/API-key). Hospital STOW endpoints in
    the demo are unauthenticated; credentials sent as `None`. A credential field can be
    added later if a real hospital DICOMweb gateway requires it (see Deferred).
  - QIDO-RS / WADO-RS / C-FIND / C-MOVE, DICOM-TLS, and connection pooling — unrelated to
    this protocol-choice feature.

---

## Research Findings

**The STOW-RS sender already exists and is reusable.** `forward_engine/egress.py:38`
`send_dicomweb(files: list[bytes], endpoint_url: str, credentials: str | None)` POSTs a
single `multipart/related; type="application/dicom"` body to `{endpoint_url}/studies`,
raising on non-2xx. `send_cstore(files, ae_title, host, port)` (egress.py:86) opens one
association, dedupes presentation contexts by `(SOP class, transfer syntax)`, and raises on
any non-success status. Both already accept `list[bytes]` — exactly the shape paths B and C
can produce. Moving these two functions into `packages/shared/shared/` makes them importable
by all three services with no behaviour change.

**No database migration is needed.**
- Auto-send config is a **key-value** table (`platform_settings`), driven by
  `services/gateway/app/auto_send_config.py` (keys `auto_send_mode`, `auto_send_ae`,
  `auto_send_host`, `auto_send_port`). Two new keys (`auto_send_protocol`, `auto_send_url`)
  slot in with no DDL.
- The result-return override is **JSONB** (`routing_rules.result_return_ae_override`,
  current shape `{"ae_title","host","port"}`). Adding `"protocol"` and `"endpoint_url"`
  keys needs no DDL — only validation changes.

**Path B producers (two of them) both build the same job payload.**
- Auto-send: `anon_engine/main.py` `_maybe_enqueue_deliver` (≈ lines 388–490). For
  `custom_pacs` it reads `auto_send_ae/host/port` from `platform_settings` and RPUSHes a
  job with `destination_ae/host/port/actor`. For `same_pacs` it reads the study's
  `source_ae_title/host/port`.
- Manual: `gateway/app/routers/studies.py` `DeliverRequest` (lines 310–313) +
  `deliver_study` (316), pushing the same payload shape to `DELIVER_JOBS`.
- Consumer: `dicom_scp/deliver.py` `_process_deliver_job` reads `destination_ae/host/port`
  and streams each file over one association. To support STOW-RS it must first collect the
  files into `list[bytes]`, then dispatch by protocol (C-STORE keeps streaming semantics;
  STOW-RS sends the batch). The raw-job bytes must still be used verbatim for `LREM`
  (CLAUDE.md gotcha #4).

**Path C resolution is centralised.** `result_ingest.py` `_get_delivery_target(job, db_factory)`
returns `(enabled, ae_title, host, port)` from `result_return_ae_override` or the source-AE
fallback. Extending it to also return `(protocol, endpoint_url)` is the single change point;
`process_result_ingest_job` then dispatches `_cstore_result` vs `send_dicomweb` at the call
site (currently `result_ingest.py:304`).

**The UI protocol-selector pattern already exists.** `services/dashboard/src/components/DestinationForm.tsx:199–209`
renders a `<select data-testid="dest-protocol">` with options `dicomweb` / `cstore` and
conditionally shows C-STORE vs DICOMweb field groups (`isCstore` / `isWebProtocol`,
lines 87–88). The Settings auto-send card (`app/(protected)/settings/page.tsx`) and
`RuleBuilder.tsx` result-return section should reuse this exact pattern (dropdown +
conditional fields).

**Validation/SSRF helpers already exist.** `gateway/app/routers/destinations.py` has
`_validate_endpoint` (HTTPS-only for dicomweb, rejects private/loopback/single-label hosts)
and `routing_rules.py` already validates override `ae_title`/`host`/`port`. The same helpers
should validate the new `endpoint_url` fields.

---

## High-Level Technical Design

*Directional guidance — not implementation specification.*

```
              packages/shared/shared/egress.py   ← single source of truth
                 send_cstore(files, ae, host, port)
                 send_dicomweb(files, url, credentials)
                        ▲              ▲              ▲
          ┌─────────────┘              │              └─────────────┐
   forward_engine                 dicom_scp                   result_engine
   (path A, unchanged       deliver.py (path B)          result_ingest.py (path C)
    dispatch logic)          dispatch on job["protocol"]   dispatch on target.protocol

  Path B config sources                         Path C config source
  ─────────────────────                         ────────────────────
  Settings → auto-send (custom_pacs)            routing rule → result-return override
    platform_settings:                            result_return_ae_override JSONB:
      auto_send_protocol  (cstore|dicomweb)         { protocol, endpoint_url,
      auto_send_url       (STOW base URL)             ae_title, host, port }
  Manual POST /studies/{alias}/deliver
    DeliverRequest.protocol + destination_url

  job payload (DELIVER_JOBS) gains:
    "protocol": "cstore" | "dicomweb",
    "destination_url": "<STOW base URL or null>"
```

Dispatch rule, identical on B and C:
`protocol == "dicomweb"` → `send_dicomweb(files, url, None)`; otherwise → C-STORE.
`same_pacs` and source-AE fallback always resolve to `cstore`.

---

## Implementation Units

### Unit 1 — Shared egress module

**Goal**: One implementation of `send_cstore` and `send_dicomweb`, importable by all three
services. No behaviour change for path A.

**Dependencies**: None.

**Files**:
- `packages/shared/shared/egress.py` (new — move the two functions + their pydicom/pynetdicom
  imports and the `convert_wrong_length_to_UN` config and timeout constants here verbatim)
- `services/forward_engine/forward_engine/egress.py` (replace bodies with
  `from shared.egress import send_cstore, send_dicomweb` re-export, OR update
  `forward_engine/main.py:41` to import from `shared.egress` and delete the local file)
- `packages/tests/test_egress.py` (new)

**Approach**: Lift `send_dicomweb` and `send_cstore` (egress.py:38–169) into the shared
package unchanged. Keep the module-level `pydicom.config.convert_wrong_length_to_UN = True`
and the `_HTTP_TIMEOUT` / `_DICOM_NETWORK_TIMEOUT` constants with them. Update forward_engine
to import from `shared.egress`. Confirm `requests` and `pynetdicom` are dependencies of the
`shared` package (add to `packages/shared/pyproject.toml` if not already present — they are
currently pulled in transitively via the services).

**Test scenarios**:
- `send_dicomweb` builds a `multipart/related` body with one `application/dicom` part per
  file and POSTs to `{url}/studies` (mock `requests.post`; assert URL, headers, boundary).
- `send_dicomweb` adds `Authorization: Bearer` only when credentials are provided.
- `send_dicomweb` raises on a non-2xx response.
- `send_cstore` raises `RuntimeError` when the association is not established (mock AE).
- forward_engine still imports and forwards correctly (existing forward_engine tests pass
  unchanged — this is the regression guard).

**Verification**: `uv run pytest packages/ -v` and `uv run pytest services/forward_engine -v` pass.

---

### Unit 2 — Path B backend: protocol on the deliver job + worker dispatch

**Goal**: The deliver job carries a protocol; the worker sends via C-STORE or STOW-RS
accordingly. Both producers (auto-send custom_pacs, manual deliver) populate it. `same_pacs`
remains C-STORE.

**Requirements**: paths-B half of the request.

**Dependencies**: Unit 1.

**Files**:
- `services/dicom_scp/dicom_scp/deliver.py` (collect files → `list[bytes]`, dispatch by protocol)
- `services/anon_engine/anon_engine/main.py` (`_maybe_enqueue_deliver`: read protocol/url for `custom_pacs`)
- `services/gateway/app/auto_send_config.py` (add `auto_send_protocol`, `auto_send_url` keys)
- `services/gateway/app/routers/config.py` (`AutoSendBody` + PATCH validation)
- `services/gateway/app/routers/studies.py` (`DeliverRequest` + `deliver_study` payload)
- `services/dicom_scp/tests/test_deliver.py`, `services/gateway/tests/test_config.py`,
  `services/gateway/tests/test_studies*.py`, `services/anon_engine/tests/...` (extend)

**Approach**:

`deliver.py` `_process_deliver_job`:
- Read `protocol = job.get("protocol", "cstore")` and `destination_url = job.get("destination_url")`.
- Enumerate objects as today, but **download every file into `files: list[bytes]`** first
  (the STOW path needs the batch; C-STORE can iterate the same list).
- Dispatch:
  - `dicomweb` → `send_dicomweb(files, destination_url, None)` (raises on failure)
  - else → C-STORE. **Prefer** calling `shared.egress.send_cstore(files, ae, host, port)`
    for consistency; if the implementer wants to retain the current per-file streaming +
    granular logging, keep the inline loop but guard it behind the `else` branch.
- Keep the existing success → `_advance_to_delivered` + `publish_study_status` logic, and the
  verbatim `raw_job` `LREM` (never re-serialise — CLAUDE.md gotcha #4).
- On STOW-RS exception: same handling as a failed C-STORE today (log, status unchanged, LREM).

`auto_send_config.py`: add `_KEY_PROTOCOL = "auto_send_protocol"`, `_KEY_URL = "auto_send_url"`;
extend `_cached`, `get()`, `seed_from_env()` (default `protocol="cstore"`, `url=""`), and
`update()` signature. Update the gateway lifespan `seed_from_env` call site to pass the new
defaults from settings (add `auto_send_protocol` / `auto_send_url` env fields to the gateway
`BaseAppSettings` subclass, defaulting to `cstore` / `""`).

`config.py` `AutoSendBody`: add `protocol: str = "cstore"`, `destination_url: str = ""`.
PATCH validation for `custom_pacs`:
- `protocol == "cstore"` → require host, port 1–65535, AE ≤ 16 chars (existing checks).
- `protocol == "dicomweb"` → require `destination_url`, must be `https://` and pass the
  SSRF host check (reuse/lift `destinations._validate_endpoint`). AE/host/port not required.
- Reject any `protocol` not in `{"cstore","dicomweb"}` with 422.

`studies.py` `DeliverRequest`: add `protocol: str = "cstore"` and `destination_url: str | None = None`;
validate the same way (cstore → ae/host/port required; dicomweb → https url required). Include
`protocol` and `destination_url` in the `DELIVER_JOBS` payload.

`anon_engine/main.py` `_maybe_enqueue_deliver`:
- `same_pacs`: unchanged; add `"protocol": "cstore"`, `"destination_url": None` to the payload.
- `custom_pacs`: also read `auto_send_protocol` and `auto_send_url` from `platform_settings`.
  If `protocol == "dicomweb"`, require `auto_send_url` (skip+warn if missing, mirroring the
  existing missing-keys guard) and set host/port/ae to the (possibly empty) values; include
  `protocol` + `destination_url` in the payload.

**Test scenarios**:
- deliver worker: job with `protocol="dicomweb"` calls `send_dicomweb` with the URL and the
  downloaded bytes; status advances to `delivered` on success (mock `send_dicomweb`).
- deliver worker: job with `protocol="cstore"` (or absent) takes the C-STORE branch (regression).
- deliver worker: `send_dicomweb` raising leaves status unchanged and LREMs the raw job.
- gateway PATCH `/config/auto-send` `custom_pacs` + `dicomweb` without a URL → 422.
- gateway PATCH `custom_pacs` + `dicomweb` + `http://…` → 422 (HTTPS required).
- gateway PATCH `custom_pacs` + `cstore` keeps existing host/port/AE validation.
- manual `POST /deliver` with `protocol="dicomweb"` enqueues a job carrying `destination_url`.
- anon_engine custom_pacs dicomweb path enqueues `protocol="dicomweb"` + url; same_pacs always
  enqueues `protocol="cstore"`.

**Verification**: `uv run pytest services/dicom_scp services/gateway services/anon_engine -v` pass.

---

### Unit 3 — Path C backend: protocol on the result-return override + dispatch

**Goal**: A routing rule's result-return override can specify STOW-RS; the result engine
delivers re-identified results via the chosen protocol. Source-AE fallback stays C-STORE.

**Requirements**: paths-C half of the request.

**Dependencies**: Unit 1.

**Files**:
- `services/gateway/app/routers/routing_rules.py` (validate `protocol` + `endpoint_url` in override)
- `services/result_engine/result_engine/result_ingest.py` (`_get_delivery_target` returns
  protocol+url; dispatch at the delivery call site)
- `services/gateway/tests/test_routing_rules.py`, `services/result_engine/tests/test_result_ingest.py` (extend)

**Approach**:

`routing_rules.py`: extend the `result_return_ae_override` validation to accept optional
`"protocol"` (`cstore` default | `dicomweb`) and `"endpoint_url"`. Rules:
- `protocol == "cstore"` (or absent) → keep current `ae_title`/`host`/`port` validation.
- `protocol == "dicomweb"` → require `endpoint_url` (https + SSRF check); `ae_title`/`host`/`port`
  optional/ignored.
- Persist as-is in the JSONB column; include in `_rule_to_dict()` output.

`result_ingest.py`:
- `_get_delivery_target` returns `(enabled, protocol, ae_title, host, port, endpoint_url)`.
  Override → read `protocol`/`endpoint_url` (default `cstore`/`None`). Source-AE fallback →
  `protocol="cstore"`, `endpoint_url=None`.
- At the delivery site (currently `_cstore_result(reid_bytes, ae, host, port)` at line 304):
  dispatch — `dicomweb` → `send_dicomweb([reid_bytes], endpoint_url, None)`; else `_cstore_result`
  (or `shared.egress.send_cstore([reid_bytes], ae, host, port)`).
- The "no delivery target" guard (line 278) must account for protocol: for `dicomweb`, the
  required field is `endpoint_url`, not `ae/host/port`.
- The `ai_result_delivered` audit metadata (lines 312–316) should record `protocol` and either
  the AE tuple or the URL.
- Retry/`ai_result_failed` logic unchanged.

**Test scenarios**:
- gateway: override with `protocol="dicomweb"` + https `endpoint_url` persists and round-trips.
- gateway: override `protocol="dicomweb"` without `endpoint_url` → 422; with `http://` → 422.
- gateway: override `protocol="cstore"` keeps ae/host/port validation.
- result engine: `dicomweb` target dispatches `send_dicomweb` with `[reid_bytes]` and the URL,
  status → `ai_result_delivered` (mock sender).
- result engine: `cstore` target / source-AE fallback takes the C-STORE branch (regression).
- result engine: `dicomweb` target with missing `endpoint_url` → `ai_result_available`
  ("no target") rather than a crash.
- result engine: STOW-RS failure increments retry_count and re-enqueues (existing behaviour).

**Verification**: `uv run pytest services/gateway services/result_engine -v` pass.

---

### Unit 4 — UI: protocol selectors on Settings and RuleBuilder

**Goal**: Operators choose C-STORE vs DICOMweb STOW-RS for auto-send (custom PACS) and for a
routing rule's result-return override, with a conditional STOW-RS URL field.

**Requirements**: "give option in UI to let user choose which one".

**Dependencies**: Units 2 and 3 (APIs accept the new fields).

**Files**:
- `services/dashboard/src/app/(protected)/settings/page.tsx` (auto-send custom_pacs card)
- `services/dashboard/src/components/RuleBuilder.tsx` (result-return override section)
- `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx` (interface + initial prop)
- `services/dashboard/src/__tests__/` (Settings + RuleBuilder tests)

**Approach**:

Settings auto-send card (shown when mode is `custom_pacs`):
- Add a Protocol `<select>` (`DICOM C-STORE` → `cstore`, `DICOMweb (STOW-RS)` → `dicomweb`),
  defaulting to `cstore`, reusing the `DestinationForm` dropdown styling/`data-testid` pattern.
- When `cstore`: show the existing AE title / host / port fields.
- When `dicomweb`: hide AE/host/port; show a single **STOW-RS Base URL** field
  (placeholder `https://pacs.example.com/dicomweb`).
- Submit `protocol` + `destination_url` in the PATCH `/config/auto-send` body; surface 422s in
  the existing error area.
- Update the "DICOM Protocol" system-info line (settings/page.tsx:411–412) to reflect the
  configured protocol instead of the hard-coded "C-STORE SCU/SCP".

RuleBuilder result-return override:
- In the result-return "customise destination" section, add the same Protocol `<select>`.
- `cstore` → existing AE/host/port inputs; `dicomweb` → a single STOW-RS URL input.
- Include `protocol` + `endpoint_url` in the `result_return_ae_override` object on submit;
  send the override as `null` when result return is on but no override is customised
  (existing behaviour).
- Update the `RoutingRule` / override TypeScript interfaces and pass the fields through the
  `initial` prop on edit.

**Test scenarios**:
- Settings: selecting `dicomweb` hides AE/host/port and shows the STOW-RS URL field; selecting
  `cstore` reverses it.
- Settings: submit with `dicomweb` sends `{ protocol: "dicomweb", destination_url }`.
- RuleBuilder: protocol toggle swaps the override field group; submit includes
  `result_return_ae_override.protocol` and `endpoint_url`.
- RuleBuilder: editing a rule with a `dicomweb` override pre-populates the URL.

**Verification**: `cd services/dashboard && npm test` passes; on the dev server, configure a
`dicomweb` custom-PACS auto-send and a `dicomweb` result-return override and confirm they persist.

---

## Dependencies Between Units

```
Unit 1 (shared egress)
   ├─▶ Unit 2 (path B backend)
   └─▶ Unit 3 (path C backend)
Units 2 + 3 ─▶ Unit 4 (UI)
```

**Recommended order**: Unit 1 → Unit 2 → Unit 3 → Unit 4. Units 2 and 3 are independent of
each other and can be done in either order after Unit 1.

---

## Deferred to Implementation

- **[Unit 1] `shared` package deps**: confirm `requests` and `pynetdicom` are declared
  dependencies of `packages/shared` (not just transitively present). Add to its `pyproject.toml`
  and refresh `uv.lock` if missing.
- **[Unit 1] Re-export vs delete**: decide whether `forward_engine/egress.py` becomes a thin
  re-export (smallest diff, keeps existing imports working) or is deleted with `main.py`
  updated to import from `shared.egress`. Re-export is lower-risk.
- **[Unit 2] C-STORE streaming vs batched**: the current deliver worker streams file-by-file
  with granular per-file logging. Using the shared `send_cstore` batches the association open
  but loses some logging granularity. Keep the inline C-STORE loop if that logging is valued;
  only the `dicomweb` branch strictly needs the batched `list[bytes]`.
- **[Units 2/3] Hospital STOW-RS auth**: this plan sends `credentials=None` for hospital-bound
  STOW-RS. If a real hospital DICOMweb gateway needs a bearer token, add an optional
  `auto_send_token` key / override `token` field and pass it to `send_dicomweb`. Out of scope
  unless the target requires it.
- **[Unit 4] Settings system-info line**: confirm whether the "DICOM Protocol" info line should
  reflect the live configured protocol or stay a static capability statement.

---

## Config / Migration Checklist

**No DDL migration.** `auto_send_protocol` / `auto_send_url` are seeded into the key-value
`platform_settings` table by `auto_send_config.seed_from_env` on gateway startup (idempotent
`INSERT … ON CONFLICT DO NOTHING`). The result-return override gains two JSONB keys — no schema
change. A `make destroy && make up`, or simply restarting the gateway, seeds the new keys; the
defaults (`cstore` / empty URL) preserve current behaviour for existing installs.

---

## Success Criteria

- An operator can set auto-send (custom PACS) to **DICOMweb STOW-RS** with a base URL in the
  dashboard; anonymised studies are then POSTed to `{url}/studies` instead of C-STOREd, and the
  study advances to `delivered` on success.
- A routing rule's result-return override can be set to **STOW-RS**; re-identified AI results
  are delivered via STOW-RS and the study reaches `ai_result_delivered`.
- Selecting **C-STORE** anywhere preserves today's exact behaviour (regression-tested).
- `same_pacs` auto-send and the source-AE result fallback continue to use C-STORE (no URL needed).
- All three egress paths call the **same** `send_cstore` / `send_dicomweb` implementation from
  `packages/shared/shared/egress.py`.
- `make test` and `cd services/dashboard && npm test` pass.
