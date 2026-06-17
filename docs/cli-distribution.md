# Edge CLI Distribution

How the `rshield` edge CLI is built, packaged, and delivered to hospitals —
the per-OS build matrix, why Windows is the odd one out, the first-run trust
prompts, and the (deferred) code-signing roadmap.

---

## What the operator actually downloads

The dashboard's **Configuration → Edge Package** form generates a per-OS zip:

```
radiantshield-edge-<site>.zip
├── rshield  (or rshield.exe on Windows)   # self-contained binary — no Python/Docker
├── config.toml                            # platform URL, PACS host/port, edge AE/port
├── profiles.toml                          # the anonymisation profile(s)
├── token                                  # long-lived edge service JWT
└── README.txt                             # OS-specific setup + first-run trust note
```

The form **injects config into a pre-built binary** — it does **not** compile
anything per submission. The binary is a build-time artifact baked into the
gateway image at `services/gateway/cli-dist/rshield-<os>`. If the matching
binary isn't baked in, the zip ships config-only and the README points to a
manual install.

> The PHI encryption key is **never** in the package — it's generated on the
> edge box on first run and never leaves it.

---

## Build matrix — why Windows is the odd one out

**PyInstaller cannot cross-compile.** A binary can only be built on its own OS.
That single fact drives the whole matrix:

| Target | Built by | Where it runs | Available from a Mac dev box? |
|---|---|---|---|
| **mac** (arm64) | `make cli-dist-mac` — PyInstaller **natively** | this Mac | ✅ yes — it's a Mac |
| **linux** (x86_64) | `make cli-dist-linux` — PyInstaller in a **Linux Docker container** (`--platform=linux/amd64`) | typical cloud servers | ✅ yes — Docker runs real Linux |
| **windows** (x86_64) | CI `windows-latest` runner — PyInstaller on **Windows** | hospital Windows boxes | ❌ no — Docker can't fake Windows |

Mac is free (we're on one). Linux is free (Docker = real Linux). **Windows is
the only OS a Mac/Linux box cannot impersonate** — so its binary must be built
on a Windows machine. We don't keep one; we use GitHub Actions' cloud
`windows-latest` runner instead (see below).

### Each time the CLI code changes
All three binaries are snapshots — they must be **rebuilt + re-baked** when the
CLI changes:

- **mac / linux:** `make cli-dist-mac && make cli-dist-linux`, then rebuild the
  gateway image (`make up` or `docker compose up -d --build gateway`).
- **windows:** re-run the CI workflow → download the artifact → drop it in
  `services/gateway/cli-dist/rshield-windows.exe` → rebuild the gateway image.

There is no "automatic on code change" — it's a deliberate rebuild step, the
same for all three; Windows just swaps a local `make` for a CI run.

---

## Building the Windows exe via CI (the no-Windows-machine path)

The workflow `.github/workflows/cli-release.yml` builds all three binaries, each
on its own runner, and collects them into `services/gateway/cli-dist/`.

Triggers: a `v*` tag **or** manual `workflow_dispatch`.

```bash
# manual run on the current branch
gh workflow run cli-release.yml --ref <branch>
gh run watch                                    # follow it
# once green, pull just the Windows artifact into the bake dir:
gh run download <run-id> -n rshield-windows -D services/gateway/cli-dist/
docker compose up -d --build gateway            # re-bake locally
```

> The CI builds a gateway **image** but does **not** push it to a registry the
> local stack pulls from (the registry-push step is intentionally commented
> out). So the local bake = "download the artifact + rebuild the gateway
> image" is done by hand after the run.

To get **both Mac architectures** (Apple Silicon + Intel), add a `macos-13`
matrix entry alongside `macos-latest` — `cli-dist-mac` only builds for the host
arch.

---

## First-run trust prompts (and the free fix)

A **downloaded, unsigned** binary trips a one-time OS trust prompt. We do **not**
code-sign (no certificate budget), so the README ships the free, symmetric
"clear the download mark" one-liner per OS:

| OS | Prompt | Free one-time fix (in the README) |
|---|---|---|
| **Windows** | "Windows protected your PC" (SmartScreen) | `Unblock-File .\rshield.exe` (PowerShell) — or *More info → Run anyway* |
| **macOS** | "unidentified developer" (Gatekeeper) | `xattr -d com.apple.quarantine rshield 2>/dev/null \|\| true` |

`Unblock-File` is the Windows analog of macOS's `xattr -d com.apple.quarantine`:
both strip the OS "came from the internet" mark (Windows stores it as the NTFS
`Zone.Identifier` alternate data stream; macOS as the `com.apple.quarantine`
xattr).

**Caveat:** `Unblock-File` clears the *Mark-of-the-Web* prompt but does **not**
vouch for publisher identity. If a hospital's **antivirus** independently
flags the unsigned PyInstaller exe on heuristics, only code-signing or an AV
allowlist fixes that. For integrity, ship/verify a **SHA-256** of the binary.

---

## Code-signing roadmap (deferred — costs money)

There is no free CA for executable signing (no "Let's Encrypt" for binaries).
When budget allows, signing removes the warnings entirely:

| Cert | ~Cost/yr | SmartScreen | Notes |
|---|---|---|---|
| **OV** (Organization Validation) | ~$100–250 | builds reputation over time (may warn at first) | key must live on FIPS-140 hardware/HSM |
| **EV** (Extended Validation) | ~$250–450 | **instant trust** from download #1 | HSM mandatory; best for hospital IT gatekeepers |

Since June 2023 the CA/Browser Forum requires the private key on FIPS-140
hardware (USB token or **cloud HSM**). For CI signing, the **cloud-HSM** route
(Azure Key Vault / DigiCert KeyLocker / SSL.com eSigner) is the only practical
one — a USB token can't plug into a GitHub runner. Signing is then one CI step
after PyInstaller (e.g. `AzureSignTool sign … --timestamp-rfc3161 …`), and the
**timestamp** keeps the signature valid past cert expiry.

Apple has the equivalent: an **Apple Developer cert + notarization** (~$99/yr)
to silence Gatekeeper on Mac.

---

## Usage differences between OSes (surface only)

Same commands, flags, output, and config files everywhere. Only shell
conventions differ:

| | mac / linux | Windows |
|---|---|---|
| invoke | `./rshield doctor` | `rshield.exe doctor` (no `./`) |
| paths | `/Users/me/studies` | `C:\Users\me\studies` |
| env var | `export RS_LEDGER_PASSPHRASE=…` | `$env:RS_LEDGER_PASSPHRASE=…` (PowerShell) |
| ledger key store | macOS Keychain | Windows DPAPI |

The generated README shows the correct invocation per OS, so operators don't
have to think about it.

---

## Known real-world friction (beyond the build)

- **Code-signing** — the biggest gap before a real deploy; without it both Mac
  and Windows show "untrusted developer" warnings hospital IT may block.
- **`--onefile` self-extraction** — adds startup latency (mitigated with a
  spinner) and some locked-down sites block execution from temp dirs;
  `--onedir` (folder install) avoids both at the cost of a multi-file download.
- **Headless Linux keystore** — no Secret Service → falls back to the `0600`
  key file (handled + surfaced in `rshield doctor`).
- **Firewall / DICOM ports** — the edge listener port must be reachable by the
  hospital PACS; VLAN/firewall rules are the usual real blocker, not our code.
