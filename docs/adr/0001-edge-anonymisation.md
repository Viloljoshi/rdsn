# 1. Anonymisation and the PHI ledger move to the edge

- Status: accepted
- Date: 2026-06-09
- Deciders: RadiantShield team

## Context and Problem Statement

RadiantShield was built as a server-side pipeline: the platform receives **raw
DICOM** (`dicom_scp`), **anonymises on the platform** (`anon_engine`), stores the
PHI↔alias mapping in a **platform Postgres vault** (`secure_ledger`), forwards to
AI vendors (`forward_engine`), and re-identifies returned results
(`result_engine`). We then added a thin edge CLI that ships **raw DICOM (with
PHI) to the platform** over the network.

The product requirement is that **no PHI or PII may traverse the public internet**
and that scrubbing happens **within the hospital's secure network** — the system
is sold as a SaaS but **deployed on-prem at each hospital** to keep patient data
inside the building. The server-side model violates this the moment the platform
is anywhere the raw-DICOM hop crosses the hospital boundary, and it concentrates
PHI custody on infrastructure we operate.

This reverses an earlier decision (recorded implicitly in the edge-CLI design):
"keep the CLI a thin transport client; anonymise on the platform; the CLI must not
import the anonymisation/`shared` code." That kept the CLI small but is
incompatible with the no-PHI-off-premise requirement.

## Decision Drivers

- **PHI must never leave the hospital** (regulatory: HIPAA / GDPR / DPDP).
- The platform should hold **no PHI custody** — reduces our compliance blast radius.
- **One audited anonymisation implementation** — no drift between edge and server.
- The edge box may be **locked-down / air-gapped** (no Docker, no Python) — the
  edge artifact must be self-contained.

## Considered Options

1. **Keep anonymisation on the platform, deploy the platform on-prem.** PHI stays
   inside the firewall *if and only if* the platform is co-located with the PACS.
2. **Anonymise at the edge; platform never sees PHI; ledger lives at the edge.**
   The CLI/agent becomes the "edge proxy": receive → anonymise → local encrypted
   PHI ledger → upload only anonymised studies + status. The platform is reduced
   to a status **dashboard + CLI-package builder**.

## Decision Outcome

**Chosen: Option 2 — anonymisation, the PHI ledger, and re-identification move to
the edge; the platform never handles PHI.**

- Anonymisation runs in the edge CLI/agent using a new shared library
  `packages/anonymiser/` (`radiantshield_anonymiser`) — the single audited copy of
  `anonymise()`, `extract_phi()`, PS3.15 validation, the tag set, AES-256-GCM
  crypto, and the manifest hash. It depends only on `pydicom` + `cryptography`
  (no FastAPI/asyncpg/`shared`) so the edge binary stays self-contained.
- The PHI vault becomes a **local encrypted store at the edge** (SQLite +
  AES-256-GCM), replacing the platform `secure_ledger`. The **encryption key is
  generated at the edge** (OS keystore — macOS Keychain / Windows DPAPI / Linux
  Secret Service — with a `0600` key-file fallback) and **never on the platform**.
- Re-identification (and Phase 2 forward-to-AI / return-to-PACS) happen at the
  edge, because the ledger is now only there.
- The platform stores **anonymised studies + status metadata only**, and gains a
  **form → package builder** that generates a per-hospital, pre-configured CLI
  download.

### Phasing

- **Phase 0 (this change):** extract `packages/anonymiser/`; re-point `anon_engine`
  + `shared.crypto`/`shared.validation` to it via backward-compat shims (no logic
  change; all existing tests pass). This is the enabling step.
- **Phase 1:** edge owns receive + anonymise + local ledger + upload; platform adds
  status/anonymised ingest + per-site auth + the package builder.
- **Phase 2:** forward-to-AI + re-id + return-to-PACS move to the edge; retire
  `anon_engine`, `secure_ledger`, `forward_engine`, `result_engine`,
  `restore_engine`, and `originals`/PHI storage from the platform.

### Consequences

- **Good:** PHI never reaches the platform; our compliance surface shrinks to
  anonymised data + status. One anonymisation engine, no drift (the extraction
  also unified `_PHI_TAGS` and `_PS315_REMOVE_TAGS` into one derived source).
  Air-gap-friendly self-contained edge binary.
- **Bad / accepted:** the CLI is **no longer thin** — it now carries the anonymiser
  lib + `cryptography` + SQLite + `keyring`, enlarging the PyInstaller binary. This
  is the explicit reversal of the prior "thin CLI" stance.
- **Box/key loss risk:** the alias↔PHI mapping lives only at the edge. The original
  study always remains in the PACS, so **patient data is not permanently lost**;
  what is lost on box/key loss is the ability to re-identify **in-flight AI
  results** (Phase 2). Mitigations: optional operator-controlled encrypted
  ledger/key backup (their custody), or deterministic (HMAC-derived) pseudonyms
  that make the ledger reconstructible from the PACS + key (deferred to Phase 2).
- **Operational:** the edge becomes a resident service (the agent), and each
  hospital must register the edge's AE in its PACS (a one-time PACS-side task).

## More Information

- Plan: `~/.claude/plans/expressive-watching-rivest.md` (phased migration).
- Enabling library: `packages/anonymiser/radiantshield_anonymiser/`.
- Superseded stance: "anonymise on the platform; keep the edge CLI a thin
  transport client" (edge-CLI bulk-import design).
