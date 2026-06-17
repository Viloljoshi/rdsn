# How the Assurance Gate Works (`rshield gate start`)

A plain-English explanation of what the Assurance Gate does, how it decides
whether a file is properly anonymised, and what happens at each step.

---

## What is the Assurance Gate?

The Assurance Gate is a **safety checker**. Someone hands you DICOM files that
are *supposed* to already be anonymised (by their own software). The gate's job
is to **double-check that claim** — to confirm no patient information (PHI) was
left behind — and report a simple **pass** or **fail**.

It does **not** anonymise anything. It only *inspects and verifies*. Think of it
as a metal detector at an airport: it doesn't pack your bag, it just checks
what's inside.

This is different from the normal `rshield agent`, which *does* the
anonymising. The gate is a separate, independent listener:

| Command | What it does |
|---------|--------------|
| `rshield agent` | Receives raw DICOM, **removes** PHI, forwards it on |
| `rshield gate start` | Receives already-anonymised DICOM, **verifies** PHI is gone |

You can run both at the same time (they use different ports), or just one.

---

## The big picture (start to finish)

```
  Their anonymiser
        │
        │  sends DICOM over the network (C-STORE)
        ▼
  ┌─────────────────────────────────────────────┐
  │  rshield gate start   (listening on a port)  │
  │                                              │
  │   1. Receive all files for a study           │
  │   2. Check each file for leftover PHI        │
  │   3. Decide: PASS or FAIL                     │
  │   4. Report the verdict to the dashboard     │
  └─────────────────────────────────────────────┘
        │
        ▼
   Dashboard shows pass/fail (alert on fail)
```

---

## Step 1 — Receiving the files

When you run `rshield gate start`, it opens a DICOM network listener (a
"C-STORE SCP") on a dedicated port and AE title — by default `RS_GATE` on port
`11120`. These come from the config that was baked in when you generated the
install command.

A study (one patient scan) is usually **many files** — one per image slice. The
sender opens a connection, sends all the files, then closes the connection. The
gate:

- **Buffers** each file in memory as it arrives, grouped by study.
- Waits until the sender **closes the connection** before judging anything.

Why wait? Because a study must be judged **as a whole**. If 199 slices are clean
but 1 still has the patient's name, the whole study fails. You can't decide that
until you've seen all the files.

> Nothing is written to disk during this — the files live in memory only, get
> checked, and are discarded. The gate is a checkpoint, not a storage system.

---

## Step 2 — Checking each file for PHI

Every file is examined by the shared detection engine
(`radiantshield_anonymiser.detect`). For each file it asks three kinds of
questions.

### Check A — Is there an official "I anonymised this" stamp?

DICOM has a standard way for an anonymiser to formally declare its work, called
the **PS3.15 compliance flag**. Two specific tags must both be present:

- `PatientIdentityRemoved = YES`
- a `DeidentificationMethodCodeSequence` (describing *how* it was anonymised)

If **both** are present, the sender is making a formal, standards-based promise
that the file is clean. This is the **only** thing that lets the gate say
"confirmed clean" with high confidence.

### Check B — Walk through every field and score it

The gate looks at every DICOM field that could contain PHI — patient name, ID,
birth date, accession number, institution, physician names, and ~600 others
defined by the DICOM standard. It even looks **inside nested sequences** (fields
that contain other fields), where PHI sometimes hides.

For each field that still has a value, it asks: **does this look like real
patient information, or a fake placeholder?**

### Check C — Is the leftover value real, or just a placeholder?

This is the clever part, explained in full below.

---

## The classification logic (the heart of it)

When a field still has a value, the gate gives it a **suspicion score**. The
higher the score, the more it looks like a fake placeholder rather than real PHI.

```
  score 6 or more   →  "dummy"      (almost certainly a fake placeholder)
  score 3 to 5      →  "ambiguous"  (could go either way — be cautious)
  score under 3     →  "phi"        (looks like real patient information)
```

The scoring is **field-aware** — it judges a value differently depending on what
kind of field it's in. The same word can mean different things in different
places.

### How different field types are judged

**Names** (e.g. PatientName)
- `"Smith^John"` — looks like a real structured name → **real PHI**
- `"ANONYMOUS^ANONYMOUS"` — every part is a placeholder word → **dummy**
- `"Unknown"` — tricky! Could be a placeholder, *or* a real surname. The gate
  marks it **ambiguous** rather than guess wrong.

**Dates** (e.g. PatientBirthDate)
- `"19850623"` — a plausible birth date → **real PHI**
- `"19000101"` — a classic fake "zero" date → **dummy**
- A year far outside the human range (before 1900 / after today) → suspicious

**ID numbers** (e.g. PatientID, AccessionNumber)
- `"MRN-00442"` — letters mixed with digits, looks like a real record number → **real PHI**
- `"0"`, `"999999"`, `"123456"` — trivial/sequential filler → **dummy**
- `"Unknown"` in an ID field → **dummy** (no real ID is the word "unknown")

**Catch-all placeholders** (any field)
- `"XXXXXX"`, `"----"`, `"****"` — repeated characters → **dummy**
- `"REMOVED"`, `"REDACTED"`, `"ANON"` — known placeholder words → **dummy**
- Even disguised ones like `"A-N-O-N"` or `"anon."` are caught, because the gate
  strips out punctuation and spacing before comparing.

### Why "Unknown" is treated carefully

This is the key design choice. A naive checker would see `"Unknown"` and assume
it's a placeholder — but `Unknown` is a real surname some people have. If the
gate wrongly called it "clean," that would be a privacy violation.

So the rule is: **when in doubt, fail safe.** An ambiguous value is treated as a
problem to be flagged, never waved through as clean. It's better to make a human
double-check a real "Unknown" than to let real PHI slip past.

---

## Step 3 — The final verdict for a study

After scoring every field in every file, the gate combines the results. **The
worst result wins:**

| If any field is… | The whole study is… | Reported as |
|------------------|---------------------|-------------|
| real PHI | `phi_present` | **FAIL** |
| only dummy/ambiguous values | `suspicious` | **FAIL** |
| clean **and** has the PS3.15 stamp | `confirmed_clean` | **PASS** |
| clean but **no** PS3.15 stamp | `confirmed_clean` (lower confidence) | **PASS** |

Two important points:

- **Only `confirmed_clean` passes.** Both `phi_present` and `suspicious` are
  treated as failures — because a "suspicious" file means someone tried to
  anonymise it but we can't fully trust the result.
- **A dummy value never counts as proof of clean anonymisation.** Finding
  `"ANONYMOUS"` tells us *someone* touched the file, but not that they did it
  *completely*. Only the official PS3.15 stamp earns full confidence.

Each verdict also carries a **confidence score** (e.g. 0.97 = 97%) so the
dashboard can show how sure the gate is.

---

## Step 4 — Reporting the result

For each study, the gate:

1. **Prints a line** in its own terminal window:
   ```
   ● GATE PASS  study=…a3f1c8d2  confidence=97%  instances=42
   ● GATE FAIL  study=…b9e04c71  state=phi_present  indicators=[...]
   ```

2. **Sends the verdict to the dashboard** (`POST /cli/gate/result`), where a
   failure raises an alert.

### A critical privacy rule in the reporting

The gate **never prints or transmits the actual PHI it finds.** If it detects a
real patient name, the report says:

```
PatientName: real-looking value [redacted]
```

…not the name itself. The only values ever shown are confirmed *dummies* (like
`"XXXXXX"`), which are safe to display because they aren't real patient data.
This is enforced in the code: a value can only be quoted in a report **after**
it has been confirmed to be a placeholder.

---

## What the gate canNOT detect

Being honest about the limits matters:

1. **Burned-in pixel text.** If a patient's name is *printed into the image
   itself* (like a scanned document or a screenshot), the gate can't see it — it
   only reads DICOM data fields, not the picture content.

2. **PHI in unusual private fields.** The gate checks the ~600 standard DICOM
   PHI fields thoroughly. A vendor hiding data in a completely non-standard,
   private location may not be covered.

3. **A real value that happens to look fake.** If a real patient is genuinely
   named "Test" or "Unknown," the gate flags it as suspicious (a false alarm) —
   which is the safe direction to err.

---

## Quick reference

```bash
# Start the gate (uses the AE title + port baked in at install time)
rshield gate start

# Override the port or AE title if needed
rshield gate start --port 11120 --ae RS_GATE

# See more detail (full DICOM protocol logs)
rshield gate start --verbose
```

**Verdict meanings:**

| Verdict | Meaning | Pass/Fail |
|---------|---------|-----------|
| `confirmed_clean` | No PHI found | ✅ PASS |
| `suspicious` | Placeholder values found, can't fully trust it | ❌ FAIL |
| `phi_present` | Real patient information still in the file | ❌ FAIL |

**The one-sentence summary:** the Assurance Gate receives supposedly-anonymised
DICOM, scores every field to tell real PHI apart from fake placeholders, and
reports a pass only when the file is genuinely clean — always failing safe when
it isn't sure.
