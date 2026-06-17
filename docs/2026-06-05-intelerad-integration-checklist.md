---
date: 2026-06-05
topic: intelerad-integration
status: checklist / actionable
---

# Intelerad Integration — Checklist

> **Nature of the task:** Intelerad speaks **standard DICOM** (no public REST API, no
> vendor SDK). So this is an **integration / configuration / testing** task, **not** a
> build. The return path is **C-STORE *push*** to the source AE (per
> [destination-config brainstorm](brainstorms/2026-04-14-001-destination-config-and-result-delivery-requirements.md)
> R12/R13) — **no Query/Retrieve SCP needed.**
>
> Tags: 🔧 code · ⚙️ config · ✅ test · 📄 doc · 🏥 on-prem-specific

## Already built (reuse — no work)

- C-STORE **SCP ingest** (accepts studies from any AE) + **C-ECHO** ack + compressed
  transfer syntaxes — `dicom_scp`.
- **Source AE/host/port captured** at ingest (`studies.source_ae_title/host/port`,
  `handler.py`) — this is how results auto-return.
- **result_engine** re-identifies and **C-STOREs results back to the source AE**, with
  per-rule `result_return_ae_override` + `result_return_enabled` (`result_ingest.py`).
- `deliver` worker C-STOREs to a **configurable** destination AE/host/port.
- **Assurance gate** runs before any egress (only clean DICOM leaves).

The DICOM round-trip (study in → anonymise → forward → result back to source AE) is
implemented and matches the documented design.

---

## Do now — no Lumis input required

### A. Connectivity & configuration ⚙️ 🏥
- [ ] Set the platform SCP **AE title** (`DICOM_AE_TITLE`) and confirm ingest port **11112**.
- [ ] Decide result-return mode: **default = auto-return to source AE** (no config). Only
      set `result_return_ae_override` on a routing rule if results must go to a different
      Intelerad AE/department than the sender.
- [ ] 🏥 Confirm **bidirectional intra-LAN reachability**: Intelerad → us (ingest 11112),
      and us → Intelerad's C-STORE SCP (the return leg). Both stay inside the hospital network.

### B. Hardening 🔧 (runbook flags these as "production, outside demo scope")
- [ ] **Calling-AE whitelist** on the ingest SCP — only accept associations from
      Intelerad's AE title (today it accepts any AE). 🔧
- [ ] ⏸️ **DICOM-TLS** option (ingest SCP + return SCU) — **DEFERRED, do NOT do now.**
      Revisit only if Lumis's security policy requires encrypting the DICOM link.
      🏥 Usually skippable on a trusted hospital VLAN.
- [ ] 🏥 Ensure port 11112 is **not internet-exposed** — firewall/VLAN only.
- [ ] Verify **private tags are preserved** on result objects (vendor AI metadata must not
      be stripped — R10). ✅🔧

### C. Conformance & interop testing — simulator + `dcm4che`, no Lumis ✅
*(Use the in-repo `pacs_simulator` as a stand-in Intelerad, plus `dcm4che` / `dciodvfy`.)*
- [ ] **C-ECHO** verification against our SCP (`echoscu` / `storescu`).
- [ ] **C-STORE a study in** (`storescu`) → confirm anonymise → forward → result C-STORE
      back to the **source AE**. ✅
- [ ] **Transfer syntaxes:** uncompressed + each compressed one the SCP advertises
      (JPEG Lossless, JPEG-LS, JPEG2000 Lossless, RLE) — verify negotiation. ✅
- [ ] **SOP classes / modalities:** CT, MR, CR, DX, US for studies; **SR / GSPS / SEG**
      for results. ✅
- [ ] **Output conformance:** validate anonymised **and** re-identified DICOM with
      `dciodvfy` / `dcm4che`. ✅
- [ ] **Full round-trip** with the simulator playing both the sending Intelerad and the
      return target (push back to source AE). ✅
- [ ] **Multi-file / multi-association** study handling (note the fragmented-send caveat —
      send all files in one association). ✅

### D. Documentation 📄
- [ ] Write a **DICOM Conformance Statement** — our AE title, role (SCP for ingest + result
      receive; SCU for return), supported SOP classes, transfer syntaxes, port. Hospital IT
      usually requires this before connecting. 📄
- [ ] **Integration runbook** — exact steps for Lumis's PACS team: how to configure Intelerad
      to send to us, and to accept our return C-STORE. 📄

---

## ⚠️ Will DEFINITELY need from Lumis to reach 100%

These cannot be finalised or sign-off-tested without them:

1. **Intelerad connection details** — their **AE title(s)**, **IP/host**, and **C-STORE
   port** (needed for the return leg target and the calling-AE whitelist).
2. **Return destination decision** — auto-return to the sending AE, or a specific
   Intelerad AE / department (`result_return_ae_override`)?
3. **Transfer syntaxes / compression actually in use** in their environment — so we
   conformance-test the exact ones (avoids surprises on real data).
4. **SOP classes / modality mix** they will send — to confirm we accept everything.
5. 🏥 **Network/firewall opening** between the RadiantShield host and Intelerad, both
   directions — their infra team's action.
6. **DICOM-TLS required? (yes/no)** — decides whether the TLS hardening item (B) is
   mandatory or optional.
7. **Access to a real Intelerad / vendor test node** for the **final interop sign-off** —
   the simulator validates conformance, but only a real Intelerad proves true interop
   (private-tag handling, character sets, vendor quirks).

**Bottom line:** Sections A–D (config, hardening, conformance testing on the simulator,
docs) can be completed **now** without Lumis. The remaining 100% is **their connection
details + firewall + a real Intelerad to test against** — everything else is ready and the
push round-trip already works.
