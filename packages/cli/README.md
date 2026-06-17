# RadiantShield Edge CLI (`rshield`)

The hospital-side **edge proxy**. It runs on a machine inside the hospital
network, **anonymises DICOM locally**, keeps the original PHI in a **local
encrypted ledger**, and uploads only anonymised studies + status to the platform.
Raw PHI never leaves the box.

See [`docs/edge-cli-guide.md`](../../docs/edge-cli-guide.md) for the full guide and
[`docs/adr/0001-edge-anonymisation.md`](../../docs/adr/0001-edge-anonymisation.md)
for the architecture decision.

## What it does (all on the edge box)

```
PACS ─► rshield ─► anonymise (PS3.15) ─► local PHI ledger ─► upload anonymised + status → platform dashboard
                                                          ─► forward anonymised → AI vendor
AI result ─► rshield ─► re-identify (local ledger) ─► C-STORE → hospital PACS
```

- Anonymisation, the PHI↔alias vault, and re-identification all run locally.
- The platform is a **status dashboard + package builder** and never sees PHI.

## Install

```bash
pipx install radiantshield-cli      # provides `rshield` (alias: `radiantshield`)
# or, from the repo:
make cli-install                    # pipx install --force ./packages/cli
make cli-binary                     # self-contained single-file binary (no Python)
make cli-image                      # Docker image
```

Most hospitals instead download a **pre-configured package** from the platform
dashboard (Edge Package form) — a zip with `config.toml`, `profiles.toml`, a baked
edge `token`, and the binary. The PHI key is generated on the box on first run.

## Quick start

```bash
rshield init                        # or drop a package's config.toml in ~/.radiantshield/
export RS_PASSWORD=…                 # not needed if using a baked token
rshield login
rshield doctor                      # gateway, auth, C-ECHO to the hospital PACS
```

## Receive + anonymise

```bash
# Live: resident agent — anonymises studies the PACS pushes, then uploads.
rshield agent --listen-port 11119 --ae RS_EDGE [--stow-port 8089]

# Bulk: folder / single file / .zip (quote paths with spaces) — anonymises + uploads.
rshield import dir "$HOME/Downloads/2nd lot DCM sample"
rshield import dir "$HOME/Downloads/studies.zip"
rshield import dir /mnt/migration --concurrency 4 --rate 30 --resume <job-id>
rshield import status <job-id>
```

- Anonymises locally with the configured profile; stores PHI in `~/.radiantshield/ledger.db`.
- Studies that still contain PHI after anonymisation are **blocked** — no files uploaded.
- Imported/received studies appear on the dashboard's Study Management view.

## AI round-trip (optional)

Set `ai_transport = cstore|stow` + the AI destination. The agent forwards
anonymised studies to the AI vendor; returned results are **re-identified at the
edge** (local ledger) and C-STOREd back to `pacs_*`. `review_required = true` holds
studies for approval before forwarding.

## Configuration

`~/.radiantshield/config.toml` — overridable via env (which wins):
`RS_GATEWAY_URL`, `RS_USERNAME`, `RS_PASSWORD`, `RS_ORG_ID`, `RS_PACS_*`,
`RS_EDGE_AE`, `RS_AI_TRANSPORT`, `RS_AI_DEST_*`, `RS_LEDGER_KEY`, `RS_HOME`.
The JWT lives at `~/.radiantshield/token` (mode `0600`); the PHI key in the OS
keystore or `~/.radiantshield/ledger.key`.

## Development

```bash
uv sync
uv run pytest packages/cli -v
uv run rshield --help
```
