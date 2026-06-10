"""radiantshield CLI — a thin client over the edge daemon's control socket.

The CLI never opens the state/vault DBs directly (the daemon owns them); `ingest`
and `status` are submitted over the localhost Unix socket. `enroll` is the one
command that runs without the daemon (it provisions the token + master key).
"""

import json
import socket

import typer

from . import main as daemon
from .settings import EdgeSettings

app = typer.Typer(help="RadiantShield edge node — bulk de-identification at the edge.", no_args_is_help=True)


def _send(socket_path: str, cmd: dict) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(socket_path)
    except OSError as exc:
        raise typer.BadParameter(
            f"edge daemon not reachable at {socket_path} — is radiantshield-agent running? ({exc})"
        ) from exc
    try:
        s.sendall(json.dumps(cmd).encode())
        chunks = []
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        s.close()
    return json.loads(b"".join(chunks).decode())


@app.command()
def enroll() -> None:
    """Enroll this edge with central and generate its local vault master key."""
    settings = EdgeSettings()
    res = daemon.do_enroll(settings)
    typer.echo(f"enrolled: edge_id={res['edge_id']} org={res['org_id']} key={res['key_path']}")


@app.command()
def ingest(folder: str, recursive: bool = typer.Option(True, help="Recurse into subfolders.")) -> None:
    """Bulk-ingest a folder of DICOM: anonymise + vault locally, forward de-identified."""
    settings = EdgeSettings()
    resp = _send(settings.control_socket_path, {"cmd": "ingest", "folder": folder, "recursive": recursive})
    if not resp.get("ok"):
        typer.echo(f"error: {resp.get('error')}", err=True)
        raise typer.Exit(1)
    s = resp["summary"]
    typer.echo(
        f"ingested {s['studies_ingested']} studies / {s['files_anonymised']} files "
        f"(skipped {s['studies_skipped']}, failed {s['studies_failed']}, "
        f"files skipped {s['files_skipped']})"
    )


@app.command()
def status() -> None:
    """Show edge pipeline counts by status."""
    settings = EdgeSettings()
    resp = _send(settings.control_socket_path, {"cmd": "status"})
    if not resp.get("ok"):
        typer.echo(f"error: {resp.get('error')}", err=True)
        raise typer.Exit(1)
    for state_name, count in resp["counts"].items():
        typer.echo(f"{state_name:16} {count}")


if __name__ == "__main__":
    app()
