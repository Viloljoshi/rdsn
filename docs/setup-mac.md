# RadiantShield Edge CLI — macOS Setup Guide

This guide walks you through installing and verifying the `rshield` edge CLI on a
Mac. No technical background is required. Follow each step in order.

---

## What you need before you start

- The **install command** copied from the RadiantShield dashboard
(Configuration → Edge CLI Setup → macOS tab)
- The **Terminal** app (open Spotlight with `Cmd + Space`, type `Terminal`, press Enter)

---

## Step 1 — Paste the install command

Open Terminal, paste the command from the dashboard, and press Enter. It looks like this:

```bash
curl -fsSL 'https://your-platform-url/cli/install/a3f1c8d2e9b04765?os=mac' | bash
```

The command is unique to your site and expires after **15 minutes**. If it has
expired, go back to the dashboard and generate a new one.

The installer will:

1. Create `~/.radiantshield/` and write your config, profiles, and token there
2. Download the `rshield` binary into `~/.radiantshield/`
3. Verify the binary checksum (tamper check)
4. Remove the macOS quarantine flag automatically
5. Run `rshield doctor` to verify connectivity

You should see output ending with something like:

```
RadiantShield edge — connectivity
┌────────────────┬────────┬────────────────────────────────────┐
│ Check          │ Status │ Detail                             │
├────────────────┼────────┼────────────────────────────────────┤
│ gateway health │ ● ok   │ https://platform.example.com/health│
│ authentication │ ● ok   │ edge token present (valid)         │
│ hospital PACS  │ ● ok   │ HOROS@10.0.0.5:11113 reachable     │
│ AI destination │ ● fail │ AI_VENDOR@... unreachable          │
└────────────────┴────────┴────────────────────────────────────┘

Install complete.
```

---

## Step 2 — Understanding the connectivity results


| Status   | Meaning                                                              |
| -------- | -------------------------------------------------------------------- |
| `● ok`   | Connected and working                                                |
| `● warn` | A setup gap (e.g. PACS not yet configured) — the agent can still run |
| `● fail` | A real problem that must be fixed before the agent will work         |


**Common failures and what to do:**


| Failure                 | Cause                                      | Fix                                                                  |
| ----------------------- | ------------------------------------------ | -------------------------------------------------------------------- |
| `gateway health ● fail` | Platform URL isn't reachable               | Check your internet/VPN; confirm the URL with your admin             |
| `authentication ● fail` | Token was not written correctly            | Re-run the install command (generate a fresh one from the dashboard) |
| `hospital PACS ● fail`  | Wrong PACS host/port, or firewall blocking | Confirm PACS IP/port with your IT team                               |
| `AI destination ● fail` | AI vendor not running                      | Expected if AI routing isn't configured — safe to ignore             |


---

## Step 3 — Add `rshield` to your PATH

The installer puts the binary in `~/.radiantshield/`. To run `rshield` from any
Terminal window without typing the full path, run this once:

```bash
echo 'export PATH="$HOME/.radiantshield:$PATH"' >> ~/.zshrc && source ~/.zshrc
```

After this, you can type `rshield` from anywhere instead of `~/.radiantshield/rshield`.

---

## Step 4 — Start the edge agent

Once `doctor` shows all real checks passing, start the agent:

```bash
~/.radiantshield/rshield agent start
# or, after adding to PATH:
rshield agent start
```

You will see a panel like this:

```
╭─ ● RadiantShield edge agent ─────────────────────────╮
│                                                        │
│  listening    0.0.0.0:11119  ·  AE RS_EDGE             │
│  return → PACS   HOROS@10.0.0.5:11113                  │
│  ledger       encrypted (local key)                    │
│                                                        │
│  anonymise locally · PHI-free upload · Ctrl-C to stop  │
╰────────────────────────────────────────────────────────╯
```

Press **Ctrl + C** to stop the agent.

---

## What gets anonymised

For every study the agent receives, **two** layers of de-identification run
locally on this Mac — patient data never leaves the box:

1. **Metadata (DICOM tags).** The full **PS3.15 Basic Confidentiality Profile**
   (~600 attributes) is applied — patient name, ID, dates, institution,
   physicians and so on are removed, blanked, dummied, or UID-remapped per the
   standard, plus any per-tag overrides from your profile.

2. **Burnt-in pixels (text painted into the image).** Some images — ultrasound
   banners, scanned forms, secondary-capture screenshots — have patient
   identifiers *drawn into the picture itself*, which metadata anonymisation
   cannot touch. The agent detects this text with on-device OCR and **blacks it
   out**. This is **built into the binary and runs automatically, fully offline**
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

Everything lives in one folder — `~/.radiantshield/` (`/Users/yourname/.radiantshield/`):


| File            | What it is                                                                |
| --------------- | ------------------------------------------------------------------------- |
| `rshield`       | The CLI binary                                                            |
| `config.toml`   | Connection settings (gateway URL, PACS, AE title, etc.)                   |
| `profiles.toml` | Anonymisation rules baked from the dashboard form                         |
| `token`         | Pre-authorised edge login token (no password needed)                      |
| `ledger.db`     | Encrypted PHI vault — auto-created on first run                           |
| `ledger.key`    | AES-256 encryption key — auto-generated on first run, never sent anywhere |


> **To uninstall:** `rm -rf ~/.radiantshield` removes everything.

---

## Quick command reference

```bash
rshield doctor                    # connectivity check
rshield agent start               # start live relay
rshield import dir ~/path/dicoms  # bulk import a folder
rshield ledger list               # view anonymised study log
rshield profiles                  # view anonymisation profiles
rshield version                   # print CLI version
rshield --help                    # list all commands
```

*(Prefix with `~/.radiantshield/` if you haven't added it to PATH yet.)*

---

## Uninstall / reset for a fresh install

Delete the entire `~/.radiantshield/` folder — that removes the binary, config, token, and the local PHI ledger in one shot:

```bash
ow 
```

Then remove the PATH line from `~/.zshrc` if you added it:

```bash
# Open ~/.zshrc in any text editor and delete the line:
# export PATH="$HOME/.radiantshield:$PATH"
```

After that, paste a fresh install command from the dashboard to start clean.

> **Note:** deleting `~/.radiantshield` also deletes `ledger.db` — the local
> encrypted PHI vault. Any AI results still in flight cannot be re-identified
> after the ledger is gone. In dev/testing this is fine; in production, back up
> `ledger.db` and `ledger.key` before wiping.

---

## Troubleshooting


| Symptom                                                               | Fix                                                                                                                               |
| --------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `command expired` / `410 Gone` when running the install command       | The install command is single-use and 15-minute limited — generate a fresh one from the dashboard                                 |
| `"rshield" cannot be opened because the developer cannot be verified` | The installer should have cleared this automatically. If it recurs, run: `xattr -d com.apple.quarantine ~/.radiantshield/rshield` |
| `command not found: rshield`                                          | Either use `~/.radiantshield/rshield`, or complete Step 3 to add it to PATH                                                       |
| Studies show `blocked` on dashboard                                   | A PHI tag survived anonymisation — contact your admin to review the profile                                                       |


---

## Need help?

Contact your RadiantShield platform administrator and share the output of
`rshield doctor` — it gives them everything they need to diagnose the issue.