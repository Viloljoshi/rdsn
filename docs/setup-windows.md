# RadiantShield Edge CLI — Windows Setup Guide

This guide walks you through installing and verifying the `rshield` edge CLI on a
Windows machine. No technical background is required. Follow each step in order.

---

## What you need before you start

- The **install command** copied from the RadiantShield dashboard
  (Configuration → Edge CLI Setup → Windows tab)
- **Windows PowerShell** (press `Win + X` and choose **Windows PowerShell** or **Terminal**)

---

## Step 1 — Paste the install command

Open **Command Prompt or PowerShell**, paste the command from the dashboard, and press Enter. It looks like this:

```powershell
curl.exe -fsSL "https://your-platform-url/cli/install/a3f1c8d2e9b04765?os=windows" | powershell -NoProfile -ExecutionPolicy Bypass -Command -
```

The command is unique to your site and expires after **15 minutes**. If it has
expired, go back to the dashboard and generate a new one.

The installer will:
1. Create `%USERPROFILE%\.radiantshield\` and write your config, profiles, and token there
2. Download `rshield.exe` into that folder
3. Verify the binary checksum (tamper check)
4. Run `Unblock-File` to clear the Windows SmartScreen download mark
5. Add `%USERPROFILE%\.radiantshield` to your PATH permanently
6. Run `rshield doctor` to verify connectivity

You should see output ending with something like:

```
RadiantShield edge — connectivity
┌────────────────┬────────┬────────────────────────────────────┐
│ Check          │ Status │ Detail                             │
├────────────────┼────────┼────────────────────────────────────┤
│ gateway health │ ● ok   │ https://platform.example.com/health│
│ authentication │ ● ok   │ edge token present (valid)         │
│ hospital PACS  │ ● ok   │ PACS@10.0.0.5:11113 reachable      │
│ AI destination │ ● fail │ AI_VENDOR@... unreachable          │
└────────────────┴────────┴────────────────────────────────────┘

Install complete. To start the agent: rshield.exe agent start
```

> **If PowerShell blocks the command with "running scripts is disabled":**
> Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then paste
> the install command again.

---

## Step 2 — Understanding the connectivity results

| Status | Meaning |
|--------|---------|
| `● ok` | Connected and working |
| `● warn` | A setup gap (e.g. PACS not yet configured) — the agent can still run |
| `● fail` | A real problem that must be fixed before the agent will work |

**Common failures and what to do:**

| Failure | Cause | Fix |
|---------|-------|-----|
| `gateway health ● fail` | Platform URL isn't reachable | Check your internet/VPN; confirm the URL with your admin |
| `authentication ● fail` | Token was not written correctly | Re-run the install command (generate a fresh one from the dashboard) |
| `hospital PACS ● fail` | Wrong PACS host/port, or firewall blocking | Confirm PACS IP/port with your IT team |
| `AI destination ● fail` | AI vendor not running | Expected if AI routing isn't configured — safe to ignore |

---

## Step 3 — Start the edge agent

The installer adds `rshield.exe` to your PATH. Open a **new** PowerShell window
(so the PATH change takes effect) and run:

```powershell
rshield.exe agent start
```

You will see a panel like this:

```
╭─ ● RadiantShield edge agent ────────────────────────╮
│                                                       │
│  listening    0.0.0.0:11119  ·  AE RS_EDGE            │
│  return → PACS   PACS@10.0.0.5:11113                  │
│  ledger       encrypted (local key)                   │
│                                                       │
│  anonymise locally · PHI-free upload · Ctrl-C to stop │
╰───────────────────────────────────────────────────────╯
```

Press **Ctrl + C** to stop the agent.

---

## What gets anonymised

For every study the agent receives, **two** layers of de-identification run
locally on this machine — patient data never leaves the box:

1. **Metadata (DICOM tags).** The full **PS3.15 Basic Confidentiality Profile**
   (~600 attributes) is applied — patient name, ID, dates, institution,
   physicians and so on are removed, blanked, dummied, or UID-remapped per the
   standard, plus any per-tag overrides from your profile.

2. **Burnt-in pixels (text painted into the image).** Some images — ultrasound
   banners, scanned forms, secondary-capture screenshots — have patient
   identifiers *drawn into the picture itself*, which metadata anonymisation
   cannot touch. The agent detects this text with on-device OCR and **blacks it
   out**. This is **built into the `.exe` and runs automatically, fully offline**
   — no extra install, no internet needed. A GPU speeds it up but is not
   required. When it runs you'll see a line like:

   ```
   Pixel redaction: blacked out 2 burnt-in region(s)
   ```

   The pixel pass is **destructive and not recoverable** (the original always
   remains in the hospital PACS). The first study after startup takes a little
   longer while the OCR engine loads, then it's fast.

> The dashboard's study detail page shows a **"Burnt-in PHI redacted · N"** badge
> when the pixel pass removed any regions, or **"Pixels scanned · clean"** when it
> ran and found none — a non-PHI audit count only (never the content).

---

## Where files are stored

Everything lives in one folder — `%USERPROFILE%\.radiantshield\`
(e.g. `C:\Users\BigStep\.radiantshield\`):

| File | What it is |
|------|------------|
| `rshield.exe` | The CLI binary |
| `config.toml` | Connection settings (gateway URL, PACS, AE title, etc.) |
| `profiles.toml` | Anonymisation rules baked from the dashboard form |
| `token` | Pre-authorised edge login token (no password needed) |
| `ledger.db` | Encrypted PHI vault — auto-created on first run |
| `ledger.key` | AES-256 encryption key — auto-generated on first run, never sent anywhere |

> **To uninstall:** delete the `%USERPROFILE%\.radiantshield` folder and remove
> it from your PATH in System Properties → Environment Variables.

---

## Quick command reference

```powershell
rshield.exe doctor                        # connectivity check
rshield.exe agent start                   # start live relay
rshield.exe import dir C:\path\to\dicoms  # bulk import a folder
rshield.exe ledger list                   # view anonymised study log
rshield.exe profiles                      # view anonymisation profiles
rshield.exe version                       # print CLI version
rshield.exe --help                        # list all commands
```

*(If `rshield.exe` is not found, open a new PowerShell window so the PATH update from the installer takes effect, or use the full path `$env:USERPROFILE\.radiantshield\rshield.exe`.)*

---

## Uninstall / reset for a fresh install

Run this in PowerShell to delete the entire `%USERPROFILE%\.radiantshield\` folder:

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.radiantshield"
```

Then remove it from your PATH so the old entry doesn't linger:

1. Press `Win + R`, type `sysdm.cpl`, press Enter
2. **Advanced** → **Environment Variables** → select `Path` under User variables → **Edit**
3. Delete the entry for `%USERPROFILE%\.radiantshield`
4. Click **OK**, then open a new PowerShell window

After that, paste a fresh install command from the dashboard to start clean.

> **Note:** deleting the folder also deletes `ledger.db` — the local encrypted
> PHI vault. In dev/testing this is fine; in production, back up `ledger.db`
> and `ledger.key` before wiping.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `command expired` / `410` error when running the install command | The install command is single-use and 15-minute limited — generate a fresh one from the dashboard |
| `rshield.exe is not recognized` | Open a **new** PowerShell window (PATH change requires a restart), or use the full path |
| Windows SmartScreen still blocks after install | Click **More info** → **Run anyway**, or run `Unblock-File "$env:USERPROFILE\.radiantshield\rshield.exe"` manually |
| `running scripts is disabled` | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once |
| Studies show `blocked` on dashboard | A PHI tag survived anonymisation — contact your admin to review the profile |

---

## Need help?

Contact your RadiantShield platform administrator and share the output of
`rshield.exe doctor` — it gives them everything they need to diagnose the issue.
