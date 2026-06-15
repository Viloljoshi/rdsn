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
~/.radiantshield/rshield agent
# or, after adding to PATH:
rshield agent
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
rshield agent                     # start live relay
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