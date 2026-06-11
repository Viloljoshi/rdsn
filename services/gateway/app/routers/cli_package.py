"""Edge CLI package builder.

Turns the dashboard's config form into a **pre-configured, downloadable edge
package**: a zip containing ``config.toml`` (gateway URL, org, hospital PACS,
edge AE), ``profiles.toml`` (the per-tag anonymisation profiles), a long-lived
**edge token** (so the hospital never types credentials), and a README with the
AE/port to register in their PACS.

The PHI encryption key is NOT in the package — it is generated at the edge on
first run. Per-OS binaries are bundled when present on the platform image
(``/app/cli-dist/rshield-<os>``); otherwise the README points to the download.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import tomli_w
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ..config import GatewaySettings
from ..dependencies import _get_settings, require_admin

router = APIRouter(prefix="/cli", dependencies=[Depends(require_admin)])

# Where per-OS binaries are baked into the platform image (optional; CI fills this).
_BINARY_DIR = Path("/app/cli-dist")
_EDGE_TOKEN_DAYS = 3650  # long-lived; rotation tracked as an ops follow-up


class PacsConfig(BaseModel):
    ae_title: str
    host: str
    port: int


class ProfileSpec(BaseModel):
    base_profile: str = "strict"  # strict | ai_friendly | research
    tag_actions: dict[str, str] = Field(default_factory=dict)


class AiDestination(BaseModel):
    transport: str = "none"  # none | cstore | stow
    ae_title: str | None = None
    host: str | None = None
    port: int | None = None
    url: str | None = None  # DICOMweb STOW-RS base URL


class PackageRequest(BaseModel):
    site_name: str
    gateway_url: str  # the platform URL the edge will reach (public/VPN)
    org_id: str | None = None
    pacs: PacsConfig | None = None
    edge_ae: str = "RS_EDGE"
    edge_listen_port: int = 11119
    profiles: dict[str, ProfileSpec] = Field(default_factory=dict)
    default_profile: str | None = None
    ai: AiDestination | None = None
    review_required: bool = False
    ledger_passphrase_required: bool = False  # envelope-encrypt the PHI ledger (Option B)
    os: str | None = None  # mac | linux | windows (selects the bundled binary)


def _mint_edge_token(settings: GatewaySettings, site: str, org_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": f"edge-{site}",
        "org_id": org_id,
        "role": "edge",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(days=_EDGE_TOKEN_DAYS)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def _config_toml(req: PackageRequest, org_id: str) -> str:
    cfg: dict = {
        "gateway_url": req.gateway_url,
        "org_id": org_id,
        "edge_ae": req.edge_ae,
        "edge_listen_port": req.edge_listen_port,
        "review_required": req.review_required,
        "ledger_passphrase_required": req.ledger_passphrase_required,
    }
    if req.pacs:
        cfg["pacs_host"] = req.pacs.host
        cfg["pacs_port"] = req.pacs.port
        cfg["pacs_ae"] = req.pacs.ae_title
    if req.ai and req.ai.transport != "none":
        cfg["ai_transport"] = req.ai.transport
        if req.ai.ae_title:
            cfg["ai_dest_ae"] = req.ai.ae_title
        if req.ai.host:
            cfg["ai_dest_host"] = req.ai.host
        if req.ai.port:
            cfg["ai_dest_port"] = req.ai.port
        if req.ai.url:
            cfg["ai_dest_url"] = req.ai.url
    return tomli_w.dumps(cfg)


def _profiles_toml(req: PackageRequest) -> str:
    profiles = req.profiles or {"strict": ProfileSpec(base_profile="strict")}
    default = req.default_profile or next(iter(profiles))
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


def _readme(req: PackageRequest, org_id: str, has_binary: bool) -> str:
    binary_line = (
        "A self-contained `rshield` binary is included — no Python or Docker needed."
        if has_binary
        else "Install the `rshield` binary for your OS, then place the config files."
    )
    is_windows = req.os == "windows"
    # How you invoke the binary differs by OS shell convention only — same command,
    # same flags, same output. Windows runs `rshield.exe` directly; Unix needs `./`.
    run = "rshield.exe" if is_windows else "./rshield"

    # Downloaded executables carry an OS "came from the internet" mark that triggers
    # a one-time trust prompt (Windows SmartScreen / macOS Gatekeeper). Clearing it
    # is a single free command — the symmetric equivalent on each OS. (No code-signing
    # certificate is used; verify integrity with the SHA-256 your admin can provide.)
    if is_windows:
        unblock = (
            "First-run trust (one-time): Windows may show \"Windows protected your\n"
            "PC\" because this .exe isn't code-signed. Either click More info ->\n"
            "Run anyway, or clear the download mark first in PowerShell:\n"
            "  Unblock-File .\\rshield.exe\n"
            "  # cmd.exe equivalent:  del rshield.exe:Zone.Identifier\n\n"
        )
    else:
        unblock = (
            "First-run trust (one-time): macOS may quarantine a downloaded binary.\n"
            "Clear the quarantine mark before running:\n"
            "  xattr -d com.apple.quarantine rshield 2>/dev/null || true\n\n"
        )

    return (
        f"RadiantShield edge package — site '{req.site_name}' (org {org_id})\n"
        f"{'=' * 60}\n\n"
        f"{binary_line}\n\n"
        + (unblock if has_binary else "")
        + "Setup:\n"
        "  1. mkdir -p ~/.radiantshield\n"
        "  2. cp config.toml profiles.toml token ~/.radiantshield/\n"
        f"  3. {run} doctor      # verifies platform + PACS connectivity\n\n"
        "Register this edge in your PACS as a destination/node:\n"
        f"  AE Title : {req.edge_ae}\n"
        f"  Port     : {req.edge_listen_port}\n"
        f"  IP       : this box's IP (shown by `{run} doctor`)\n\n"
        "Then run the resident agent to anonymise pushed studies:\n"
        f"  {run} agent\n\n"
        "Note: the PHI encryption key is generated on THIS box on first run and\n"
        "never leaves it. Patient data is anonymised locally; the platform only\n"
        "ever receives anonymised studies + status.\n"
        + (
            "\nLEDGER PIN: this edge requires an operator PIN to open the PHI\n"
            "ledger. On first run you'll be asked to SET it — a numeric PIN of at\n"
            "least 4 digits (remember it — it cannot be recovered). The agent and\n"
            "`rshield ledger` will prompt for it; for an unattended service set\n"
            "RS_LEDGER_PASSPHRASE in the environment.\n"
            if req.ledger_passphrase_required
            else ""
        )
    )


@router.post("/package")
def build_package(
    req: PackageRequest,
    user: dict = Depends(require_admin),
    settings: GatewaySettings = Depends(_get_settings),
) -> Response:
    """Generate a pre-configured edge package zip for download."""
    org_id = req.org_id or user["org_id"]
    token = _mint_edge_token(settings, req.site_name, org_id)

    bin_suffix = ".exe" if req.os == "windows" else ""
    binary_path = _BINARY_DIR / f"rshield-{req.os}{bin_suffix}" if req.os else None
    has_binary = bool(binary_path and binary_path.is_file())

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("config.toml", _config_toml(req, org_id))
        zf.writestr("profiles.toml", _profiles_toml(req))
        zf.writestr("token", token)
        zf.writestr("README.txt", _readme(req, org_id, has_binary))
        if has_binary:
            # Write the binary with the executable bit set so the hospital can run
            # it straight from the unzipped folder (no chmod needed).
            name = f"rshield{'.exe' if req.os == 'windows' else ''}"
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o755 << 16  # -rwxr-xr-x
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, binary_path.read_bytes())

    filename = f"radiantshield-edge-{req.site_name}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
