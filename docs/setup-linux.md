# RadiantShield Edge CLI — Linux Setup Guide

This guide walks you through installing and verifying the `rshield` edge CLI on a
Linux machine. Follow each step in order.

---

## What you need before you start

- The **install command** copied from the RadiantShield dashboard
  (Configuration → Edge CLI Setup → Linux tab)
- A terminal session on the machine where the agent will run
- `curl` and `bash` (present on virtually all Linux systems)

---

## Step 1 — Paste the install command

Open a terminal, paste the command from the dashboard, and press Enter. It looks like this:

```bash
curl -fsSL 'https://your-platform-url/cli/install/a3f1c8d2e9b04765?os=linux' | bash
```

The command is unique to your site and expires after **15 minutes**. If it has
expired, go back to the dashboard and generate a new one.

The installer will:
1. Create `~/.radiantshield/` and write your config, profiles, and token there
2. Download the `rshield` binary into `~/.radiantshield/`
3. Verify the binary checksum (tamper check)
4. Run `rshield doctor` to verify connectivity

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

Install complete.
To start the agent:  ~/.radiantshield/rshield agent
To add to PATH, add this to ~/.zshrc or ~/.bashrc:
  export PATH="$HOME/.radiantshield:$PATH"
```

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
| `gateway health ● fail` | Platform URL isn't reachable | Check network/firewall; confirm the URL with your admin |
| `authentication ● fail` | Token was not written correctly | Re-run the install command (generate a fresh one from the dashboard) |
| `hospital PACS ● fail` | Wrong PACS host/port, or firewall blocking | Confirm PACS IP/port with your IT team |
| `AI destination ● fail` | AI vendor not running | Expected if AI routing isn't configured — safe to ignore |

---

## Step 3 — Add `rshield` to your PATH

The installer puts the binary in `~/.radiantshield/`. To run `rshield` from
anywhere without typing the full path, add it to your PATH once:

```bash
echo 'export PATH="$HOME/.radiantshield:$PATH"' >> ~/.bashrc && source ~/.bashrc
```

After this you can type `rshield` from any directory instead of `~/.radiantshield/rshield`.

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
│  return → PACS   PACS@10.0.0.5:11113                   │
│  ledger       encrypted (local key)                    │
│                                                        │
│  anonymise locally · PHI-free upload · Ctrl-C to stop  │
╰────────────────────────────────────────────────────────╯
```

Press **Ctrl + C** to stop the agent.

---

## Step 5 — (Optional) Run as a systemd service

For production servers, run the agent as a background service that starts
automatically on boot:

```bash
sudo tee /etc/systemd/system/rshield.service > /dev/null <<EOF
[Unit]
Description=RadiantShield Edge Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
ExecStart=$HOME/.radiantshield/rshield agent
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable rshield
sudo systemctl start rshield

# Check it's running
sudo systemctl status rshield

# Follow live logs
sudo journalctl -u rshield -f
```

---

## Where files are stored

Everything lives in one folder — `~/.radiantshield/`:

| File | What it is |
|------|------------|
| `rshield` | The CLI binary |
| `config.toml` | Connection settings (gateway URL, PACS, AE title, etc.) |
| `profiles.toml` | Anonymisation rules baked from the dashboard form |
| `token` | Pre-authorised edge login token (no password needed) |
| `ledger.db` | Encrypted PHI vault — auto-created on first run |
| `ledger.key` | AES-256 encryption key — auto-generated on first run, never sent anywhere |

> On headless servers the encryption key falls back to `~/.radiantshield/ledger.key`
> (no Secret Service available). Back it up if you use the AI round-trip feature.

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

Delete the entire `~/.radiantshield/` folder:

```bash
rm -rf ~/.radiantshield
```

Then remove the PATH line from `~/.bashrc` (or `~/.zshrc`) if you added it:

```bash
# Open the file in any editor and delete the line:
# export PATH="$HOME/.radiantshield:$PATH"
```

If you set up the systemd service, also remove that:

```bash
sudo systemctl stop rshield
sudo systemctl disable rshield
sudo rm /etc/systemd/system/rshield.service
sudo systemctl daemon-reload
```

After that, paste a fresh install command from the dashboard to start clean.

> **Note:** deleting `~/.radiantshield` also deletes `ledger.db` — the local
> encrypted PHI vault. In dev/testing this is fine; in production, back up
> `ledger.db` and `ledger.key` before wiping.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `command expired` / `410` error when running the install command | The install command is single-use and 15-minute limited — generate a fresh one from the dashboard |
| `permission denied` when running `rshield` | Run `chmod +x ~/.radiantshield/rshield` |
| `command not found: rshield` | Either use `~/.radiantshield/rshield`, or complete Step 3 to add it to PATH |
| `doctor` shows keystore warning | Normal on headless Linux — falls back to `~/.radiantshield/ledger.key` automatically |
| Studies show `blocked` on dashboard | A PHI tag survived anonymisation — contact your admin to review the profile |
| Agent crashes immediately | Run `~/.radiantshield/rshield agent --verbose` for full logs, or check `journalctl -u rshield` if using systemd |

---

## Need help?

Contact your RadiantShield platform administrator and share the output of
`rshield doctor` — it gives them everything they need to diagnose the issue.
