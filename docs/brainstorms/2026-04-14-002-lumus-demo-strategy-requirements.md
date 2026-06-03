---
date: 2026-04-14
topic: lumus-demo-strategy
---

# Lumus Imaging — Client Demo Strategy

## Problem Frame

Lumus Imaging (lumusimaging.com.au) is a 150-clinic, 3M-exams-per-year Australian
diagnostic imaging network actively investing in AI-powered diagnostics. They already
send studies to AI vendors (CAD, nodule detection, fracture detection). The Privacy Act
(Australian equivalent of GDPR/HIPAA) requires them to control exactly which patient data
leaves their network and to prove it on demand.

Their pain is not "should we use AI" — they are already committed to it. Their pain is:
**"How do we protect PHI when studies leave our PACS to go to an AI vendor, and how do
we prove compliance if the Privacy Commissioner asks?"**

The demo is a 30-minute Zoom call. The audience is likely a mix of technical (PACS/IT)
and business stakeholders.

---

## Core Narrative (The One Thing to Convey)

> "Every time Lumus sends a study to an AI vendor, raw patient PHI leaves your control.
> RadiantShield sits between your PACS and every AI vendor. It strips PHI automatically,
> routes each study to the right vendor based on rules you configure, then re-identifies
> results when they come back — so your radiologists see the AI output linked to the right
> patient. And if the Privacy Commissioner calls tomorrow, the complete audit trail is one
> click away."

Lead with **their specific situation** (3M exams, AI investment, Privacy Act), not generic
compliance marketing. The goal is for them to say "that's exactly what we need" within
the first 3 minutes.

---

## Requirements

**Demo Narrative**
- R1. Open with the Lumus-specific hook: reference their scale (3M exams/year, 150 clinics),
  their AI investment, and the Privacy Act exposure — before showing any software.
- R2. The core story arc is: PHI leaves PACS → RadiantShield strips it → AI vendor gets
  clean data → results come back → PHI re-injected → patient-linked result in PACS.
  Every demo segment maps to a node in this arc.
- R3. Never lead with features. Lead with the pain, then show the solution.

**Demo Flow (30 minutes total)**

- R4. **Segment 1 — Hook (3 min):** Verbal only, no screen sharing yet.
  Say: "You're sending studies to AI vendors today. Every send contains raw PHI.
  If one of those vendors has a breach, can you tell the Privacy Commissioner which
  specific patients were affected and exactly when? Let me show you how RadiantShield
  makes that a one-click answer."

- R5. **Segment 2 — Live Pipeline (12 min):** Screen share. Show in order:
  1. Dashboard login — clean, professional. Compliance badge strip visible.
  2. Terminal: `storescu -c DICOM_SCP@localhost:11112 sample.dcm` — say "this is the
     same DICOM C-STORE protocol your Intelerad PACS uses."
  3. Dashboard: watch status badges cycle `receiving → received → anonymising → anonymised`
     in real time. Say "automatic — no manual steps."
  4. PHI diff (money shot): show terminal output side-by-side — original has PatientName,
     anonymised has it removed. Say "35 PHI tags stripped per DICOM PS3.15 Annex E — the
     international standard for Safe Harbor de-identification."
  5. Click study detail — show alias_id (UUID), SHA-256 checksums. Say "the original
     patient identity is never in an API response or a log. Only the alias lives here."

- R6. **Segment 3 — AI Routing Story (8 min):** This is the differentiator for Lumus.
  1. Navigate to Routing Rules in the dashboard.
  2. Show a rule: "CT studies → [AI vendor A]". Say "you configure once per vendor.
     Every matching study routes automatically."
  3. Navigate to Destinations. Show a configured destination (DICOM/HTTP/HTTPS).
     Say "supports any protocol your AI vendor uses — DICOM C-STORE, REST, or HTTPS push."
  4. Explain the result delivery flow: "When the AI vendor returns results, RadiantShield
     re-identifies the study — PHI is injected back from the encrypted ledger — and the
     restored study is available for your PACS to pull."
  5. If time allows: show Review Queue / PHI assurance gate — "burned-in pixel PHI
     detected before it leaves the building."

- R7. **Segment 4 — Compliance Story (5 min):**
  1. Open Audit Log. Show the event table: anonymised, forwarded, restored — each with
     timestamp, org, actor, outcome.
  2. Say: "The Privacy Commissioner asks tomorrow: which studies went to [vendor X] in
     March? Filter by destination. Export. Done."
  3. Point at compliance badges: HIPAA, GDPR-equivalent, DICOM PS3.15. Say "these aren't
     marketing — each badge maps to a control we just demonstrated live."

- R8. **Segment 5 — Q&A / Next Steps (2 min):** End with a concrete ask.
  Suggested: "We'd like to connect with your PACS/IT team to run a pilot on a subset of
  your CT workflow. What would that evaluation process look like for you?"

**Video Call Preparation**
- R9. Run `make demo-reset` the morning of the call. Re-run the full smoke test
  (DEMO_RUNBOOK.md Section 3) at least 1 hour before start. Never skip it.
- R10. Have two browser tabs open before the call starts: (1) dashboard login page,
  (2) dashboard logged in as admin with studies pre-populated from the smoke test.
  Switch to tab 2 after the hook so the live C-STORE send is the only live action.
- R11. Pre-compute the PHI diff and save the output to a text file. On video call,
  paste the output into the terminal rather than running `dcmdump` live — avoids
  awkward waits and package-not-found errors on screenshare.
- R12. Use a real CT scan series as sample DICOM (multiple files in one study), not a
  single synthetic image. A multi-file study makes the routing and ZIP download story
  more convincing. TCIA (tcia.cancer.gov) has freely available de-identified CT datasets.
- R13. Do NOT show the MinIO console. It is a technical implementation detail that
  adds nothing for a Zoom audience and adds confusion ("why do you have S3?").
- R14. Do NOT show setup scripts, `.env` files, or `docker compose ps` output.
  The stack is already running — show what it does, not how it runs.
- R15. Rehearse once end-to-end the day before. Time it. If over 28 minutes, cut
  Segment 3 to routing rules only (skip Review Queue).

**Positioning for Lumus Specifically**
- R16. Reference Intelerad by name: "RadiantShield integrates with your Intelerad
  infrastructure — it receives studies via DICOM C-STORE, the same protocol Intelerad
  uses for inter-system routing."
- R17. Reference the Privacy Act (not HIPAA): Lumus operates under the Australian
  Privacy Act 1988 and the My Health Records Act. Frame compliance in those terms.
- R18. Reference their AI investment: "You're already running AI-powered diagnostics.
  RadiantShield makes that workflow Privacy Act-compliant without slowing it down."
- R19. Reference scale: "At 3 million exams per year across 150 clinics, manual
  de-identification is not an option. This is fully automated."

---

## Success Criteria

- Lumus stakeholders say unprompted "this is what we need" or ask how quickly a pilot
  could start — within the first 15 minutes of the demo.
- The PACS/IT person does not ask "how does this integrate with Intelerad?" because it
  was answered proactively in Segment 2.
- The business stakeholder does not ask "what about compliance?" because it was
  answered proactively in Segment 4.
- The demo ends with a concrete next step (pilot scope, follow-up call, technical eval).

---

## Scope Boundaries

- Do not discuss pricing, SLAs, or multi-tenancy setup during the demo — if asked,
  defer: "let's schedule a technical deep-dive for that."
- Do not show the PACS Simulator UI during the demo — it's an internal test tool, not
  a client-facing product. Use `storescu` CLI only.
- Do not show raw database queries, migration scripts, or internal service URLs.
- Pixel PHI OCR masking / Review Queue is optional — include only if time allows and
  only after the core story is complete.

---

## Key Decisions

- **Lead with AI routing, not basic anonymization**: Basic DICOM anonymization is a
  commodity. Lumus's specific pain is PHI exposure to AI vendors. The routing + result
  delivery story is the differentiator.
- **Intelerad-compatible framing**: Lumus runs Intelerad. Positioning as a middleware
  layer that sits in front of Intelerad removes the "replace our PACS" objection.
- **Privacy Act, not HIPAA**: Lumus is Australian. Mentioning HIPAA is fine as a
  reference point, but the Privacy Act 1988 and APP (Australian Privacy Principles)
  are the compliance story that resonates.
- **Video call format requires pre-computation**: Live terminal commands are risky on
  Zoom (lag, font size, distraction). Pre-run and screenshot/paste anything that doesn't
  need to be live. The only truly live action should be the C-STORE send.

---

## Outstanding Questions

### Resolve Before Planning
*(None — this is a presentation strategy, not a feature build.)*

### Deferred to Planning
- [Affects R12][Needs research] Source a realistic multi-file CT study from TCIA or
  dcm4che samples for demo use. Confirm it has realistic PatientName / DOB tags that
  make the PHI diff visually clear.
- [Affects R16][Technical] Confirm that a basic `storescu` send to port 11112 matches
  the Intelerad-to-SCP association handshake well enough to use as a demo proxy without
  caveats.

---

## Next Steps

The demo strategy is defined. Two options:

1. **Run the demo now** — use this document as the script. Everything is already built.
   Rehearse once with `make demo-reset` + smoke test, then go.

2. **Polish the platform first** → `/ce:brainstorm` one more pass on any gaps in the
   dashboard or routing UI that would hurt the demo impression before the Lumus call.
