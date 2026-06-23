"""Edge CLI install command builder.

Replaces the old ZIP-download flow with a **one-liner install command** per OS.

Flow
----
1. Admin POSTs to ``POST /cli/package`` (admin-only).
   The gateway stores the install payload (config, profiles, edge JWT) in Valkey
   under a short random ID (16 hex chars) with a 15-minute TTL, then returns
   three one-liner commands — one per OS — each containing only that short ID.

   Example command (all three OS flavours are similarly short):
       curl -fsSL 'https://gw/cli/install/a3f1c8d2e9b04765?os=mac' | bash

2. Operator pastes the command for their OS into a terminal.  The command hits
   ``GET /cli/install/{id}?os=<mac|linux|windows>`` — a **public** endpoint
   (the short ID IS the auth).  The gateway:
   - Fetches and atomically deletes the payload from Valkey (single-use)
   - Returns 410 if the ID is not found (already used or expired)
   - Streams back a self-contained shell/PowerShell script with config, profiles,
     and the long-lived edge JWT embedded as base64

3. ``GET /cli/download/{os}`` is a **public** endpoint that serves the pre-built
   binary.  Binaries contain no secrets; making this public avoids race conditions
   and simplifies the script.

Security
--------
- Install ID: 15-min TTL in Valkey; atomically deleted on first fetch (single-use)
- Edge JWT: inside the script body over HTTPS — never in the command URL
- Shell history: command contains only a short random ID, not secrets or config
- Binary integrity: script verifies SHA-256 before using the binary
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
import tomllib
from datetime import timedelta
from pathlib import Path

import asyncpg
import tomli_w
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .. import db
from ..config import GatewaySettings
from ..dependencies import _get_settings, get_current_user, require_admin
from ..redis_client import get_client as get_redis

router = APIRouter(prefix="/cli")

# Pre-built OS binaries baked into the platform image by CI.
_BINARY_DIR = Path("/app/cli-dist")

# Long-lived edge service token — ~10 years.
_EDGE_TOKEN_DAYS = 3650

# How long the install payload lives in Valkey before it expires.
_INSTALL_TTL = int(timedelta(minutes=15).total_seconds())
_INSTALL_TTL_MINUTES = 15

_VALID_OS = {"mac-arm64", "mac-intel", "linux", "windows"}


# ── Pydantic models ───────────────────────────────────────────────────────────

class PacsConfig(BaseModel):
    ae_title: str
    host: str
    port: int


class ProfileSpec(BaseModel):
    base_profile: str = "strict"
    tag_actions: dict[str, str] = Field(default_factory=dict)


class AiDestination(BaseModel):
    transport: str = "none"  # none | cstore | stow
    ae_title: str | None = None
    host: str | None = None
    port: int | None = None
    url: str | None = None


class GateConfig(BaseModel):
    ae_title: str = "RS_GATE"
    port: int = 11120


class PackageRequest(BaseModel):
    site_name: str
    # Human-friendly name for this edge CLI instance, shown against each study in
    # the dashboard. Distinct from site_name (which scopes the edge identity/JWT).
    cli_name: str | None = None
    gateway_url: str
    org_id: str | None = None
    # Mode flags — at least one must be True.
    mode_anon: bool = True   # anonymisation engine
    mode_gate: bool = False  # assurance gate
    # Anonymisation fields (only used when mode_anon=True)
    pacs: PacsConfig | None = None
    edge_ae: str = "RS_EDGE"
    edge_listen_port: int = 11119
    # Where the edge gets studies from: "pacs" (C-STORE listener) or "local"
    # (watch a folder). When "local", watch_folder is required.
    input_source: str = "pacs"
    watch_folder: str | None = None
    # Optional: local folder where anonymised studies are also saved (local mode).
    output_folder: str | None = None
    profiles: dict[str, ProfileSpec] = Field(default_factory=dict)
    default_profile: str | None = None
    ai: AiDestination | None = None
    review_required: bool = False
    ledger_passphrase_required: bool = False
    # Assurance gate fields (only used when mode_gate=True)
    gate_ae: str = "RS_GATE"
    gate_port: int = 11120


# ── Edge token ────────────────────────────────────────────────────────────────

def _mint_edge_token(settings: GatewaySettings, site: str, org_id: str) -> str:
    """Long-lived edge service JWT (~10 years, role=edge)."""
    import jwt
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    payload = {
        "sub": f"edge-{site}",
        "org_id": org_id,
        "role": "edge",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(days=_EDGE_TOKEN_DAYS)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


# ── Install payload store (Valkey) ────────────────────────────────────────────

def _install_key(install_id: str) -> str:
    return f"rs:install:{install_id}"


def _store_install_payload(redis, config_toml: str, profiles_toml: str, edge_token: str) -> str:
    """Store the install payload in Valkey under a short random ID.

    Returns the install ID (16 hex chars).  The entry expires after 15 minutes
    and is deleted on first fetch, making it single-use.
    """
    install_id = os.urandom(8).hex()  # 16 hex chars — short but unguessable
    payload = json.dumps({
        "cfg": base64.b64encode(config_toml.encode()).decode(),
        "prf": base64.b64encode(profiles_toml.encode()).decode(),
        "etk": edge_token,
    })
    redis.set(_install_key(install_id), payload, ex=_INSTALL_TTL)
    return install_id


def _fetch_and_consume_payload(redis, install_id: str) -> dict | None:
    """Atomically fetch and delete the install payload.

    Returns the parsed payload dict on first call, None if already used or expired.
    Uses a Lua script so fetch + delete is atomic (no window for replay).
    """
    lua = """
local v = redis.call('GET', KEYS[1])
if v then
    redis.call('DEL', KEYS[1])
    return v
end
return nil
"""
    result = redis.eval(lua, 1, _install_key(install_id))
    if result is None:
        return None
    return json.loads(result)


# ── Config / profile builders ─────────────────────────────────────────────────

def _config_toml(req: PackageRequest, org_id: str) -> str:
    cfg: dict = {
        "gateway_url": req.gateway_url,
        "org_id": org_id,
        "mode_anon": req.mode_anon,
        "mode_gate": req.mode_gate,
    }
    if req.cli_name:
        cfg["cli_name"] = req.cli_name
    if req.mode_anon:
        cfg["input_source"]             = req.input_source
        if req.input_source == "local":
            if req.watch_folder:
                cfg["watch_folder"] = req.watch_folder
            if req.output_folder:
                cfg["output_folder"] = req.output_folder
        else:
            cfg["edge_ae"]              = req.edge_ae
            cfg["edge_listen_port"]     = req.edge_listen_port
        cfg["review_required"]          = req.review_required
        cfg["ledger_passphrase_required"] = req.ledger_passphrase_required
        if req.input_source != "local" and req.pacs:
            cfg["pacs_host"] = req.pacs.host
            cfg["pacs_port"] = req.pacs.port
            cfg["pacs_ae"]   = req.pacs.ae_title
        if req.ai and req.ai.transport != "none":
            cfg["ai_transport"] = req.ai.transport
            if req.ai.ae_title:
                cfg["ai_dest_ae"]   = req.ai.ae_title
            if req.ai.host:
                cfg["ai_dest_host"] = req.ai.host
            if req.ai.port:
                cfg["ai_dest_port"] = req.ai.port
            if req.ai.url:
                cfg["ai_dest_url"]  = req.ai.url
    if req.mode_gate:
        cfg["gate_ae"]   = req.gate_ae
        cfg["gate_port"] = req.gate_port
    return tomli_w.dumps(cfg)


def _profiles_toml(req: PackageRequest) -> str:
    profiles = req.profiles or {"strict": ProfileSpec(base_profile="strict")}
    default  = req.default_profile or next(iter(profiles))
    if default not in profiles:
        default = next(iter(profiles))
    doc = {
        "default": default,
        "profiles": {
            name: {"base_profile": p.base_profile, "tag_actions": p.tag_actions}
            for name, p in profiles.items()
        },
    }
    return tomli_w.dumps(doc)


# ── Binary helpers ────────────────────────────────────────────────────────────

def _binary_path(os_name: str) -> Path:
    suffix = ".exe" if os_name == "windows" else ""
    return _BINARY_DIR / f"rshield-{os_name}{suffix}"


def _is_mac(os_name: str) -> bool:
    return os_name in ("mac-arm64", "mac-intel")


def _binary_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Install script generators ─────────────────────────────────────────────────

def _pixel_hint() -> str:
    """One-line note: burnt-in pixel redaction (RapidOCR) is bundled in the binary
    and runs automatically, offline — no extra install needed."""
    return (
        "\n"
        'echo ""\n'
        'echo "Burnt-in pixel redaction (blacks out PHI painted into the image — e.g."\n'
        'echo "ultrasound banners) is built into the binary and runs automatically,"\n'
        'echo "offline. No extra install needed."\n'
    )


def _bash_script(
    os_name: str,
    gateway_url: str,
    config_b64: str,
    profiles_b64: str,
    edge_token: str,
    binary_sha: str,
) -> str:
    binary_url = f"{gateway_url.rstrip('/')}/cli/download/{os_name}"
    sha_cmd = (
        'shasum -a 256 "$HOME/.radiantshield/rshield" | awk \'{print $1}\''
        if _is_mac(os_name)
        else 'sha256sum "$HOME/.radiantshield/rshield" | awk \'{print $1}\''
    )
    xattr_line = (
        'xattr -d com.apple.quarantine "$HOME/.radiantshield/rshield" 2>/dev/null || true'
        if _is_mac(os_name)
        else "# (no quarantine flag on Linux)"
    )
    return f"""\
#!/usr/bin/env bash
# RadiantShield edge installer — generated, single-use
set -euo pipefail

BINARY_URL="{binary_url}"
EXPECTED_SHA="{binary_sha}"
CONFIG_B64="{config_b64}"
PROFILES_B64="{profiles_b64}"
EDGE_TOKEN="{edge_token}"

echo "RadiantShield edge installer"
echo "----------------------------"

mkdir -p "$HOME/.radiantshield"

printf '%s' "$CONFIG_B64"   | base64 -d > "$HOME/.radiantshield/config.toml"
printf '%s' "$PROFILES_B64" | base64 -d > "$HOME/.radiantshield/profiles.toml"
printf '%s' "$EDGE_TOKEN"          > "$HOME/.radiantshield/token"
chmod 600 "$HOME/.radiantshield/token" "$HOME/.radiantshield/config.toml"

echo "Downloading rshield binary (~180 MB)..."
# --progress-bar shows a live download bar (drop -s/silent, keep -fSL for
# fail-on-error + follow-redirects).
curl -fSL --progress-bar "$BINARY_URL" -o "$HOME/.radiantshield/rshield"
chmod +x "$HOME/.radiantshield/rshield"

echo "Verifying checksum..."
ACTUAL_SHA=$({sha_cmd})
if [ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]; then
  echo "ERROR: binary checksum mismatch — download may be corrupt" >&2
  echo "  expected: $EXPECTED_SHA" >&2
  echo "  got:      $ACTUAL_SHA" >&2
  exit 1
fi
echo "Checksum OK"

{xattr_line}

echo ""
echo "Running connectivity check..."
"$HOME/.radiantshield/rshield" doctor

echo ""
echo "Install complete."
echo "To start the agent:  ~/.radiantshield/rshield agent start"
echo "To add to PATH, add this to ~/.zshrc or ~/.bashrc:"
echo '  export PATH="$HOME/.radiantshield:$PATH"'
{_pixel_hint()}"""


def _pixel_hint_ps() -> str:
    """PowerShell variant of :func:`_pixel_hint`."""
    return (
        '\nWrite-Host ""\n'
        'Write-Host "Burnt-in pixel redaction (blacks out PHI painted into the image"\n'
        'Write-Host "— e.g. ultrasound banners) is built into the .exe and runs"\n'
        'Write-Host "automatically, offline. No extra install needed."\n'
    )


def _powershell_script(
    gateway_url: str,
    config_b64: str,
    profiles_b64: str,
    edge_token: str,
    binary_sha: str,
) -> str:
    binary_url = f"{gateway_url.rstrip('/')}/cli/download/windows"
    return f"""\
# RadiantShield edge installer — generated, single-use
$ErrorActionPreference = 'Stop'

$dir    = "$env:USERPROFILE\\.radiantshield"
$binary = "$dir\\rshield.exe"

Write-Host "RadiantShield edge installer"
Write-Host "----------------------------"

New-Item -ItemType Directory -Force -Path $dir | Out-Null

[System.Convert]::FromBase64String('{config_b64}')   | Set-Content "$dir\\config.toml"   -Encoding Byte
[System.Convert]::FromBase64String('{profiles_b64}') | Set-Content "$dir\\profiles.toml" -Encoding Byte
[System.Text.Encoding]::ASCII.GetBytes('{edge_token}') | Set-Content "$dir\\token" -Encoding Byte

Write-Host "Downloading rshield.exe (~180 MB)..."
# curl.exe --progress-bar = fast download + a live bar. (Invoke-WebRequest's
# default progress UI throttles large downloads badly.) curl.exe ships with Win10+
# and is already used by the install one-liner, so it's present.
curl.exe -fSL --progress-bar '{binary_url}' -o "$binary"

Write-Host "Verifying checksum..."
$hash     = (Get-FileHash $binary -Algorithm SHA256).Hash.ToLower()
$expected = '{binary_sha}'
if ($hash -ne $expected) {{
    Write-Error "Checksum mismatch`n  expected: $expected`n  got: $hash"
    exit 1
}}
Write-Host "Checksum OK"

Unblock-File $binary

# Add to the PERSISTENT user PATH (registry) so `rshield.exe` works in BOTH cmd.exe
# and PowerShell, and in every future terminal — not just the PowerShell profile
# (which cmd.exe never reads, and which only applies to new PowerShell sessions).
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -notlike "*$dir*") {{
    [Environment]::SetEnvironmentVariable('Path', "$userPath;$dir", 'User')
    Write-Host "Added $dir to your user PATH."
}}
# Also update THIS session so the doctor check below can call the binary by name.
$env:PATH += ";$dir"

Write-Host ""
Write-Host "Running connectivity check..."
& $binary doctor

Write-Host ""
Write-Host "Install complete."
Write-Host "To start the agent now (works in THIS window):"
Write-Host "  Command Prompt:  %USERPROFILE%\\.radiantshield\\rshield.exe agent start"
Write-Host "  PowerShell:      & '$binary' agent start"
Write-Host ""
Write-Host "rshield.exe was added to your PATH. In any NEW cmd or PowerShell window, just run:"
Write-Host "  rshield.exe agent start"
{_pixel_hint_ps()}"""


# ── PS3.15 tag table ──────────────────────────────────────────────────────────

# Locate the JSON via the installed package (works both in Docker where the
# anonymiser is installed as a wheel, and locally where it's an editable install).
@functools.lru_cache(maxsize=1)
def _load_ps315_table() -> dict:
    try:
        # Preferred: resolve via the installed package location (works in Docker).
        import radiantshield_anonymiser as _pkg
        pkg_path = Path(_pkg.__file__).parent / "ps315_table.json"
        with pkg_path.open() as fh:
            return json.load(fh)
    except Exception:
        # Fallback: monorepo source layout (local dev without editable install).
        fallback = Path(__file__).parents[4] / "packages/anonymiser/radiantshield_anonymiser/ps315_table.json"
        with fallback.open() as fh:
            return json.load(fh)


@router.get("/ps315-tags")
def ps315_tags() -> dict:
    """Return the full PS3.15 DICOM tag table used by the anonymiser engine.

    Public endpoint — the table contains no secrets, only DICOM standard
    metadata (tag addresses, keywords, baseline actions).  Used by the dashboard
    profile editor to populate the tag-search suggestions dropdown.
    """
    return _load_ps315_table()


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/package", dependencies=[Depends(require_admin)])
def build_package(
    req: PackageRequest,
    request: Request,
    user: dict = Depends(require_admin),
    settings: GatewaySettings = Depends(_get_settings),
    redis=Depends(get_redis),
) -> dict:
    """Generate per-OS install commands for a hospital edge.

    Stores the install payload in Valkey (15-min TTL, single-use) and returns
    three short one-liner commands — one per OS.  The command URL contains only
    a 16-char random ID; no secrets or config appear in the command itself.
    """
    if not req.mode_anon and not req.mode_gate:
        raise HTTPException(status_code=422, detail="At least one mode (mode_anon or mode_gate) must be enabled.")
    if req.mode_anon and req.input_source == "local" and not (req.watch_folder or "").strip():
        raise HTTPException(status_code=422, detail="Local input source requires a watch_folder path.")

    org_id = req.org_id or user["org_id"]

    config_toml   = _config_toml(req, org_id)
    profiles_toml = _profiles_toml(req)
    edge_token    = _mint_edge_token(settings, req.site_name, org_id)

    install_id = _store_install_payload(redis, config_toml, profiles_toml, edge_token)

    gw = req.gateway_url.rstrip("/")
    return {
        "mac_arm64": f"curl -fsSL '{gw}/cli/install/{install_id}?os=mac-arm64' | bash",
        "mac_intel": f"curl -fsSL '{gw}/cli/install/{install_id}?os=mac-intel' | bash",
        "linux":     f"curl -fsSL '{gw}/cli/install/{install_id}?os=linux' | bash",
        # curl.exe (not the PowerShell `curl` alias) piped into `powershell -Command -`,
        # which reads the script from stdin — the Windows analog of `curl ... | bash`.
        # Works identically from Command Prompt and PowerShell. Double quotes round the
        # URL because cmd.exe treats single quotes literally.
        "windows":   f'curl.exe -fsSL "{gw}/cli/install/{install_id}?os=windows" | powershell -NoProfile -ExecutionPolicy Bypass -Command -',
        "expires_in_minutes": _INSTALL_TTL_MINUTES,
    }


@router.get("/install/{install_id}")
def install_script(
    install_id: str,
    os: str = "linux",
    redis=Depends(get_redis),
) -> PlainTextResponse:
    """Serve the self-contained install script for the requested OS.

    Public endpoint — the short install ID is the auth.
    Single-use and time-limited: the Valkey entry is atomically deleted on
    first fetch.  Returns 410 Gone if the ID has already been used or expired.
    """
    if os not in _VALID_OS:
        raise HTTPException(
            status_code=400,
            detail=f"os must be one of: {', '.join(sorted(_VALID_OS))}",
        )

    # Validate the binary exists BEFORE consuming the single-use token. Otherwise a
    # missing/misnamed binary 503s *after* the atomic GET+DEL has already burned the
    # install ID — turning a transient server-side problem into a permanently dead
    # command that forces the operator to regenerate. The token is precious; check
    # everything that can fail without it first.
    bin_path = _binary_path(os)
    if not bin_path.is_file():
        raise HTTPException(
            status_code=503,
            detail=f"No pre-built binary available for {os}. Contact your administrator.",
        )

    payload = _fetch_and_consume_payload(redis, install_id)
    if payload is None:
        raise HTTPException(
            status_code=410,
            detail="This install command has already been used or has expired. Generate a fresh one from the dashboard.",
        )

    config_b64   = payload["cfg"]
    profiles_b64 = payload["prf"]
    edge_token   = payload["etk"]

    try:
        gateway_url = tomllib.loads(base64.b64decode(config_b64).decode()).get("gateway_url", "")
    except Exception:
        gateway_url = ""

    binary_sha = _binary_sha256(bin_path)

    if os == "windows":
        script     = _powershell_script(gateway_url, config_b64, profiles_b64, edge_token, binary_sha)
        media_type = "text/plain; charset=utf-8"
    else:  # mac-arm64, mac-intel, linux
        script     = _bash_script(os, gateway_url, config_b64, profiles_b64, edge_token, binary_sha)
        media_type = "text/x-sh; charset=utf-8"

    return PlainTextResponse(content=script, media_type=media_type)


@router.post("/gate/result")
async def gate_result(
    result: dict,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Receive a pass/fail verdict from the Assurance Gate running at the edge.

    The edge's ``rshield gate start`` process calls this endpoint after checking
    each received study (tag-level + burnt-in pixel-level).  The verdict is
    persisted to ``gate_results`` so the dashboard can surface a distinct
    Assurance Gate view; on failure an alert is surfaced there.

    Body shape (all PHI-safe — the edge redacts real values before sending)::

        {
            "study_uid_alias": "<trailing slice of the UID — no real PHI>",
            "status": "pass" | "fail",
            "state": "confirmed_clean" | "suspicious" | "phi_present",
            "indicators": ["PatientName still present", ...],
            "confidence": 0.97,
            "instance_count": 12,
            "site": "general-hospital"
        }
    """
    status = result.get("status")
    if status not in ("pass", "fail"):
        raise HTTPException(status_code=422, detail="status must be 'pass' or 'fail'")

    org_id = user["org_id"]
    study_uid_alias = str(result.get("study_uid_alias") or "unknown")[:128]
    state = result.get("state")
    if state not in ("confirmed_clean", "suspicious", "phi_present", None):
        state = None
    indicators = result.get("indicators") or []
    if not isinstance(indicators, list):
        indicators = []
    # Cap to keep payloads bounded; values are already redacted by the edge.
    indicators = [str(i)[:300] for i in indicators[:20]]
    confidence = result.get("confidence")
    confidence = float(confidence) if isinstance(confidence, (int, float)) else None
    instance_count = result.get("instance_count")
    instance_count = int(instance_count) if isinstance(instance_count, int) else None
    site = result.get("site")
    site = str(site)[:128] if site is not None else None
    cli_name = result.get("cli_name")
    cli_name = str(cli_name)[:128] if cli_name is not None else None

    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO gate_results
                (org_id, site, cli_name, study_uid_alias, status, state,
                 indicators, confidence, instance_count)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9)
            """,
            org_id,
            site,
            cli_name,
            study_uid_alias,
            status,
            state,
            json.dumps(indicators),
            confidence,
            instance_count,
        )

    import structlog
    log = structlog.get_logger()
    log.info(
        "assurance_gate_result",
        org_id=org_id,
        site=site,
        study=study_uid_alias,
        status=status,
        state=state,
        indicators=indicators,
        confidence=confidence,
        instance_count=instance_count,
    )

    return {"received": True, "status": status}


@router.get("/gate/results")
async def list_gate_results(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: str | None = Query(None, description="Filter by verdict: pass | fail"),
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Paginated list of Assurance Gate verdicts for the caller's org (newest first).

    PHI-safe: only the edge-supplied study_uid_alias, verdict, state, redacted
    indicator strings and non-PHI counts are returned.
    """
    if status is not None and status not in ("pass", "fail"):
        raise HTTPException(status_code=422, detail="status must be 'pass' or 'fail'")

    org_id = user["org_id"]
    offset = (page - 1) * limit

    async with pool.acquire() as conn:
        if status is not None:
            rows = await conn.fetch(
                """
                SELECT id::text, site, cli_name, study_uid_alias, status, state,
                       indicators, confidence, instance_count, created_at
                FROM gate_results
                WHERE org_id = $1 AND status = $4
                ORDER BY created_at DESC
                LIMIT $2 OFFSET $3
                """,
                org_id,
                limit,
                offset,
                status,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT id::text, site, cli_name, study_uid_alias, status, state,
                       indicators, confidence, instance_count, created_at
                FROM gate_results
                WHERE org_id = $1
                ORDER BY created_at DESC
                LIMIT $2 OFFSET $3
                """,
                org_id,
                limit,
                offset,
            )

    results = [_gate_row_to_dict(r) for r in rows]
    return {"results": results, "page": page, "limit": limit}


@router.get("/gate/results/{result_id}")
async def get_gate_result(
    result_id: str,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Detail for a single Assurance Gate verdict.

    Returns 404 (not 403) when the id belongs to a different org — prevents
    existence disclosure to callers with valid JWTs from other orgs.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                """
                SELECT id::text, site, cli_name, study_uid_alias, status, state,
                       indicators, confidence, instance_count, created_at
                FROM gate_results
                WHERE org_id = $1 AND id = $2::uuid
                """,
                org_id,
                result_id,
            )
        except (ValueError, asyncpg.DataError):
            row = None

    if row is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "gate_result_not_found",
                               "message": "Gate result not found"}},
        )

    return _gate_row_to_dict(row)


def _gate_row_to_dict(r) -> dict:
    """Project a gate_results row to a PHI-safe JSON dict."""
    indicators = r["indicators"]
    if isinstance(indicators, str):
        try:
            indicators = json.loads(indicators)
        except (ValueError, TypeError):
            indicators = []
    return {
        "id": r["id"],
        "site": r["site"],
        "cli_name": r["cli_name"],
        "study_uid_alias": r["study_uid_alias"],
        "status": r["status"],
        "state": r["state"],
        "indicators": indicators or [],
        "confidence": r["confidence"],
        "instance_count": r["instance_count"],
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
    }


@router.get("/download/{os}")
def download_binary(os: str) -> FileResponse:
    """Serve the pre-built rshield binary for the given OS.

    Public endpoint — the binary itself contains no secrets.
    Integrity is verified by the install script via the SHA-256 embedded
    in the script body (delivered over HTTPS from /cli/install/{id}).
    """
    if os not in _VALID_OS:
        raise HTTPException(
            status_code=400,
            detail=f"os must be one of: {', '.join(sorted(_VALID_OS))}",
        )

    path = _binary_path(os)
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"Binary for {os} is not available on this platform.",
        )

    filename = "rshield.exe" if os == "windows" else "rshield"
    # _binary_sha256 reads in 64 KB chunks — does not load the whole file.
    sha256 = _binary_sha256(path)

    # FileResponse streams the binary in chunks rather than loading ~180 MB into
    # RAM before sending. Custom headers are merged with the Content-Disposition
    # that FileResponse sets automatically.
    return FileResponse(
        path=path,
        media_type="application/octet-stream",
        filename=filename,
        headers={"X-Binary-SHA256": sha256},
    )
