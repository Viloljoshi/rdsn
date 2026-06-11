"""radiantshield CLI.

Commands:
  anonymize  — standalone, interactive: prompt for a DICOM folder, anonymise it
               locally, write de-identified files out, vault the PHI locally.
               No daemon, no central, no enrollment required.
  enroll     — provision the edge (token + local master key) against central.
  ingest     — (daemon) bulk-ingest a folder; forwards de-identified studies.
  status     — (daemon) show pipeline counts.

`ingest`/`status` talk to the running daemon over a localhost Unix socket; the CLI
never opens the daemon's state DB directly.
"""

import json
import os
import socket
import sqlite3
import tempfile

import typer

from . import keymgr
from . import main as daemon
from .ingest import Ingestor
from .settings import EdgeSettings
from .state import EdgeState
from .vault import EdgeVault

app = typer.Typer(help="RadiantShield edge — bulk DICOM de-identification.", no_args_is_help=True)

# Default home for the standalone `anonymize` command's vault + key + state.
_ANON_HOME = os.path.expanduser("~/.radiantshield")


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
def anonymize(
    input_dir: str = typer.Option(None, "--in", help="Folder of DICOM files to anonymise."),
    output_dir: str = typer.Option(None, "--out", help="Where to write de-identified files."),
    org_id: str = typer.Option("local", "--org", help="Org label for the local PHI vault."),
) -> None:
    """Anonymise a folder of DICOM, fully self-contained (no daemon/central needed).

    Prompts for the input (and output) folder if not given. Each study is
    de-identified locally; the PHI is stored in a local encrypted vault under a
    master key auto-created at ~/.radiantshield/anonymize_master.key (back it up to
    keep re-identification possible). A strict PHI gate blocks any study that would
    still contain PHI.
    """
    if not input_dir:
        input_dir = typer.prompt("Path to the DICOM folder to anonymise")
    input_dir = os.path.expanduser(input_dir.strip())
    if not os.path.isdir(input_dir):
        typer.echo(f"error: not a folder: {input_dir}", err=True)
        raise typer.Exit(1)
    if not output_dir:
        output_dir = typer.prompt("Output folder for de-identified files", default="./anonymized")
    output_dir = os.path.expanduser(output_dir.strip())

    os.makedirs(_ANON_HOME, exist_ok=True)
    key_path = os.path.join(_ANON_HOME, "anonymize_master.key")
    if not os.path.exists(key_path):
        keymgr.save_master_key(key_path, keymgr.generate_master_key())
        typer.echo(f"created local vault key: {key_path} (0600 — back this up)")
    master = keymgr.load_master_key(key_path=key_path)

    # Persistent vault (PHI recoverable across runs) + a THROWAWAY state DB so the
    # command always re-processes the folder and writes output (no cross-run dedup).
    vault = EdgeVault(os.path.join(_ANON_HOME, "anonymize_vault.db"), master)
    state_fd, state_path = tempfile.mkstemp(prefix="rs_anonymize_state_", suffix=".db")
    os.close(state_fd)
    try:
        state = EdgeState(state_path)
        ingestor = Ingestor(
            org_id=org_id, vault=vault, state=state, master_key=master, staging_dir=output_dir,
        )
        typer.echo(f"anonymising DICOM under {input_dir} …")
        s = ingestor.ingest_folder(input_dir, recursive=True)
    finally:
        for p in (state_path, state_path + "-wal", state_path + "-shm"):
            if os.path.exists(p):
                os.unlink(p)

    typer.echo(
        f"done: {s.studies_ingested} studies / {s.files_anonymised} files de-identified "
        f"→ {output_dir}/<study>/  (skipped {s.studies_skipped}, failed {s.studies_failed})"
    )
    typer.echo(f"PHI vaulted locally at {_ANON_HOME}/anonymize_vault.db")
    if s.studies_failed:
        typer.echo("warning: some studies failed the strict PHI gate and were NOT written.", err=True)


@app.command(name="vault-show")
def vault_show(
    org: str = typer.Option("local", "--org", help="Org label (anonymize='local', daemon='demo-org')."),
    home: str = typer.Option(None, "--home", help="Vault dir (default ~/.radiantshield)."),
    db: str = typer.Option(None, "--db", help="Full path to a vault .db (overrides --home)."),
    key: str = typer.Option(None, "--key", help="Full path to the master key (overrides --home)."),
) -> None:
    """Decrypt and print the PHI stored in a local vault.

    Defaults to the standalone `anonymize` vault (~/.radiantshield). To inspect
    the DAEMON vault (folder ingest / Orthanc push), point at it:

        radiantshield vault-show --db ~/radiantshield-edge/edge_vault.db \\
            --key ~/radiantshield-edge/edge_master.key --org demo-org

    The .db is opened READ-ONLY (safe even while the daemon is running) and each
    record is decrypted with the master key — proving the vault holds the original
    PHI, recoverable only with the key. (The raw file shows only ciphertext.)
    """
    home = os.path.expanduser(home) if home else _ANON_HOME
    db_path = os.path.expanduser(db) if db else os.path.join(home, "anonymize_vault.db")
    key_path = os.path.expanduser(key) if key else os.path.join(home, "anonymize_master.key")
    if not os.path.exists(db_path):
        typer.echo(f"no vault found at {db_path}", err=True)
        raise typer.Exit(1)
    if not os.path.exists(key_path):
        typer.echo(f"no master key at {key_path} — cannot decrypt", err=True)
        raise typer.Exit(1)

    vault = EdgeVault(db_path, keymgr.load_master_key(key_path=key_path))
    # Read-only connection: never write/checkpoint a vault the daemon may be using
    # (a read-write open from an external tool is what corrupts a live WAL db).
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        aliases = [r[0] for r in conn.execute(
            "SELECT alias_id FROM alias_mappings ORDER BY created_at"
        ).fetchall()]
    finally:
        conn.close()

    typer.echo(f"{len(aliases)} study(ies) vaulted in {db_path}\n")
    for a in aliases:
        phi = vault.lookup(org, a) or {}
        typer.echo(f"alias {a}")
        typer.echo(f"    PatientName      {phi.get('PatientName')}")
        typer.echo(f"    PatientID        {phi.get('PatientID')}")
        typer.echo(f"    AccessionNumber  {phi.get('AccessionNumber')}")
        typer.echo(f"    real StudyUID    {phi.get('StudyInstanceUID')}")
        typer.echo("")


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
