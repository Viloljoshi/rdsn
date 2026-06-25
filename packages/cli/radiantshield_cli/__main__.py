"""``rs`` — RadiantShield edge CLI entrypoint (Typer).

Command groups:
  rshield init / login / doctor   — setup + connectivity
  rshield import dir|status       — bulk ingest into the platform
  rshield export download|to-pacs — bulk extract back to disk / PACS
  rshield agent                   — resident relay (PACS push in, results out)
  rshield gate start              — assurance gate (verify already-anonymised DICOM)
  rshield profiles list|show      — inspect the local anonymisation profiles
  rshield provision destination|rule|profile  — light setup over the gateway API
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from . import __version__
# NOTE: agent/auth/exporter/importer/provision pull heavy deps (pynetdicom,
# pydicom, the anonymiser). They are imported lazily inside the commands that use
# them so light commands (version, --help, ledger, profiles) start fast.
from .config import load_config
from .profiles import load_profiles
from .constants import (
    DEFAULT_CONCURRENCY,
    DEFAULT_EDGE_AE,
    DEFAULT_EDGE_LISTEN_PORT,
    DEFAULT_STOW_PORT,
)

import sys as _sys
console = Console(force_terminal=_sys.stdout.isatty())
app = typer.Typer(
    name="rshield",
    help=(
        "RadiantShield edge CLI — anonymise DICOM locally, relay to AI, "
        "re-identify, and return to the PACS. PHI never leaves the box."
    ),
    epilog="Run a command with --help for its options.  Docs: docs/horos-roundtrip-pipeline.md",
    no_args_is_help=True,
    # Built-in shell completion is disabled: shell detection (`shellingham`) can't
    # resolve the shell inside the PyInstaller binary, so the built-in handlers
    # either crash or print an unhelpful error. We intercept the completion flags
    # ourselves (see _root) with a clear message instead.
    add_completion=False,
)
import_app = typer.Typer(help="Bulk import DICOM into the platform.", no_args_is_help=True)
export_app = typer.Typer(help="Bulk export completed studies out of the platform.", no_args_is_help=True)
provision_app = typer.Typer(help="Light provisioning over the gateway API.", no_args_is_help=True)
profiles_app = typer.Typer(
    help="Inspect the anonymisation profiles baked into this edge.",
    invoke_without_command=True,
)
ledger_app = typer.Typer(
    help="Inspect the LOCAL PHI ledger — original↔alias mappings. Stays on this box.",
    no_args_is_help=True,
)
gate_app = typer.Typer(
    help="Assurance Gate — verify already-anonymised DICOM contains no PHI.",
    no_args_is_help=True,
)
agent_app = typer.Typer(
    help="Edge relay agent — anonymise locally, relay to AI (long-running).",
    invoke_without_command=True,
)
app.add_typer(import_app, name="import")
app.add_typer(export_app, name="export")
app.add_typer(provision_app, name="provision")
app.add_typer(profiles_app, name="profiles")
app.add_typer(ledger_app, name="ledger")
app.add_typer(gate_app, name="gate")
app.add_typer(agent_app, name="agent")


def _job_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


def _err(msg: str) -> None:
    console.print(f"[bold red]✗[/] {msg}")
    raise typer.Exit(code=1)


def _ok(msg: str) -> None:
    console.print(f"[green]✓[/] {msg}")


# Chatty libraries whose INFO logs bury the agent's own events. Quieted unless -v.
_NOISY_LOGGERS = (
    "pynetdicom", "pynetdicom.acse", "pynetdicom.dimse", "pynetdicom.dul",
    "pynetdicom.association", "pynetdicom.events", "pynetdicom._handlers",
    "httpx", "httpcore",
)


def _configure_agent_logging(verbose: bool) -> None:
    """Clean, colourised agent logs by default; full protocol chatter with -v.

    RichHandler gives a dim timestamp + subtle highlighting. Our own event lines
    opt into colour markup per-record (agent.py); third-party logs stay plain, and
    the noisy pynetdicom/httpx streams are quieted unless ``-v``.
    """
    from rich.logging import RichHandler

    handler = RichHandler(
        console=console,
        show_time=True,
        show_level=False,
        show_path=False,
        markup=False,  # third-party logs plain; our lines set record.markup themselves
        rich_tracebacks=True,
        log_time_format="[%H:%M:%S]",
    )
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        handlers=[handler],
        force=True,
    )
    if not verbose:
        for name in _NOISY_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)


# ── root callback (intercepts shell-completion flags gracefully) ──────────────
def _completion_unavailable(value: bool) -> None:
    if value:
        console.print(
            "[yellow]Shell completion isn't available in the packaged binary[/] "
            "(shell detection doesn't work inside the single-file build).\n"
            "[dim]For completion, install from source:[/] pipx install radiantshield_cli"
        )
        raise typer.Exit()


@app.callback()
def _root(
    # Hidden so they don't clutter --help, but still caught here instead of
    # crashing or erroring with a bare "No such option".
    _show_completion: bool = typer.Option(
        False, "--show-completion", hidden=True, is_eager=True, callback=_completion_unavailable,
    ),
    _install_completion: bool = typer.Option(
        False, "--install-completion", hidden=True, is_eager=True, callback=_completion_unavailable,
    ),
) -> None:
    # No docstring on purpose — keep the app's `help=` text as the root help.
    pass


# ── version ───────────────────────────────────────────────────────────────────
@app.command()
def version() -> None:
    """Print the CLI version."""
    console.print(f"[bold cyan]RadiantShield[/] edge CLI  [dim]v{__version__}[/]")


# ── profiles ──────────────────────────────────────────────────────────────────
_ACTION_STYLE = {
    # operator vocabulary (profile overrides)
    "keep": "green",
    "remove": "red",
    "replace": "yellow",
    "offset": "cyan",
    # PS3.15 baseline vocabulary (inherited from the base profile)
    "blank": "yellow",
    "dummy": "magenta",
    "remap_uid": "blue",
}


@profiles_app.callback(invoke_without_command=True)
def profiles_root(ctx: typer.Context) -> None:
    """List the anonymisation profiles baked into this edge (the default is applied
    to every study). Use `rshield profiles show <name>` for the full per-tag rules."""
    if ctx.invoked_subcommand is not None:
        return
    cfg = load_config()
    ps = load_profiles(cfg.profiles_path)
    exists = cfg.profiles_path.exists()
    table = Table(
        title=f"Anonymisation profiles  ({cfg.profiles_path if exists else 'built-in default'})"
    )
    table.add_column("Profile", style="bold")
    table.add_column("Base")
    table.add_column("Default", justify="center")
    table.add_column("Tag rules", justify="right")
    for name, prof in ps.profiles.items():
        table.add_row(
            name,
            prof.base_profile or "strict",
            "● applied" if name == ps.default_name else "",
            str(len(prof.tag_actions)),
        )
    console.print(table)
    console.print(f"Applied to every study: [bold]{ps.default_name}[/]")
    if not exists:
        console.print(
            "[yellow]No profiles.toml found[/] — falling back to built-in Strict "
            "(full PS3.15 Safe-Harbor removal). Re-generate the edge package to bake "
            "custom profiles."
        )
    console.print("[dim]Full per-tag rules: rshield profiles show <name>[/]")


@profiles_app.command("list")
def profiles_list(ctx: typer.Context) -> None:
    """Alias for `rshield profiles` — list the local anonymisation profiles."""
    profiles_root(ctx)


# Well-known PHI tags surfaced in the default (non --all) `profiles show` view.
_RECOGNISABLE_PHI = [
    "00100010",  # PatientName
    "00100020",  # PatientID
    "00100030",  # PatientBirthDate
    "00100040",  # PatientSex
    "00101010",  # PatientAge
    "00080050",  # AccessionNumber
    "00080020",  # StudyDate
    "00080090",  # ReferringPhysicianName
    "00080080",  # InstitutionName
    "00081070",  # OperatorsName
    "00104000",  # PatientComments
]


@profiles_app.command("show")
def profiles_show(
    name: str = typer.Argument(..., help="Profile name (e.g. Strict, AI-Friendly, Research)"),
    show_all: bool = typer.Option(False, "--all", help="Show every resolved PS3.15 tag, not just the sample"),
) -> None:
    """Show what a profile does to each DICOM tag (resolved effective ruleset).

    The effective action per tag is the profile's explicit override if set,
    otherwise the PS3.15 Table E.1-1 baseline. A profile with no overrides still
    shows the full inherited baseline — it is not "no rules".
    """
    from radiantshield_anonymiser import resolve_effective_actions

    cfg = load_config()
    ps = load_profiles(cfg.profiles_path)
    if name not in ps.profiles:
        _err(f"profile {name!r} not found. Available: {', '.join(ps.profiles) or '(none)'}")
    prof = ps.profiles[name]
    base = prof.base_profile or "strict"
    is_default = " · applied to every study" if name == ps.default_name else ""

    resolved = resolve_effective_actions(prof.tag_actions)
    n_overrides = sum(1 for r in resolved if r.overridden)
    n_conditional = sum(1 for r in resolved if r.conditional)

    console.print(f"[bold]{name}[/]  base: [cyan]{base}[/]{is_default}")
    if n_overrides:
        console.print(f"[dim]{n_overrides} per-tag override(s) on top of the {base} base. Effective rules:[/]")
    else:
        console.print(f"[dim]Inherits the {base} base, no per-tag overrides. Effective rules:[/]")

    # ── Summary: counts by action (most common first) + a few example keywords ─
    by_action: dict[str, list[str]] = {}
    for r in resolved:
        by_action.setdefault(r.action, []).append(r.keyword)

    summary = Table.grid(padding=(0, 2))
    summary.add_column(justify="left")
    summary.add_column(justify="right", style="dim")
    summary.add_column()
    for action, kws in sorted(by_action.items(), key=lambda kv: -len(kv[1])):
        style = _ACTION_STYLE.get(action, "white")
        examples = ", ".join(kws[:3])
        more = "…" if len(kws) > 3 else ""
        summary.add_row(f"[{style}]{action}[/]", str(len(kws)), f"[dim]{examples}{more}[/]")
    console.print(summary)
    if n_conditional:
        console.print(f"[dim]· {n_conditional} conditional (a retain option may soften the action)[/]")
    if base == "research":
        console.print("[dim]· research base also retains safe non-identifying private tags[/]")

    # ── Detail table: full (--all) or a recognizable-PHI sample ───────────────
    if show_all:
        rows = resolved
    else:
        wanted = {h: i for i, h in enumerate(_RECOGNISABLE_PHI)}
        rows = sorted(
            (r for r in resolved if r.tag_hex in wanted),
            key=lambda r: wanted[r.tag_hex],
        )

    table = Table()
    table.add_column("Tag", style="dim")
    table.add_column("Keyword")
    table.add_column("Action")
    table.add_column("", style="dim")  # markers
    for r in rows:
        style = _ACTION_STYLE.get(r.action, "white")
        markers = []
        if r.overridden:
            markers.append("override")
        if r.conditional:
            markers.append("conditional")
        formatted_tag = f"({r.tag_hex[:4]},{r.tag_hex[4:]})"
        table.add_row(formatted_tag, r.keyword, f"[{style}]{r.action}[/]", " · ".join(markers))
    console.print(table)

    if not show_all:
        console.print(f"[dim]… +{len(resolved) - len(rows)} more — rshield profiles show {name} --all[/]")


@profiles_app.command("edit")
def profiles_edit(
    name: str = typer.Argument(..., help="Profile to edit (e.g. Strict, AI-Friendly, Research)"),
) -> None:
    """Open an interactive full-screen editor for a profile's per-tag rules.

    Edits ~/.radiantshield/profiles.toml on THIS box only (the platform's record
    is not changed). ↑/↓ to move, space to cycle the action, k/r/p/o to set
    keep/remove/replace/offset, d to make it the applied default, Ctrl+S to save.
    """
    cfg = load_config()
    ps = load_profiles(cfg.profiles_path)
    if name not in ps.profiles:
        _err(f"profile {name!r} not found. Available: {', '.join(ps.profiles) or '(none)'}")
    if not cfg.profiles_path.exists():
        _err(
            "no profiles.toml on this box — nothing to edit. Re-generate the edge "
            "package from the dashboard to bake profiles in."
        )
    from .profile_editor import run_editor

    run_editor(cfg.profiles_path, ps, name)


_VALID_BASES = ("strict", "ai_friendly", "research")


@profiles_app.command("add")
def profiles_add(
    name: str = typer.Argument(..., help="New profile name (e.g. MyVendor)"),
    base: str = typer.Option("strict", "--base", help=f"Base profile: {', '.join(_VALID_BASES)}"),
    make_default: bool = typer.Option(False, "--default", help="Apply this profile to every study"),
    no_edit: bool = typer.Option(False, "--no-edit", help="Just create it; skip the interactive editor"),
) -> None:
    """Create a new LOCAL anonymisation profile, then open the editor.

    Writes a new profile (chosen base + no per-tag overrides) into
    ~/.radiantshield/profiles.toml on THIS box only — the platform's record is
    not changed. Adjust per-tag rules in the editor, or later with
    `rshield profiles edit`.
    """
    from .profiles import Profile, save_profiles

    cfg = load_config()
    if not name.strip():
        _err("profile name must not be empty")
    if base not in _VALID_BASES:
        _err(f"invalid base {base!r}. Choose one of: {', '.join(_VALID_BASES)}")

    ps = load_profiles(cfg.profiles_path)
    if name in ps.profiles:
        _err(f"profile {name!r} already exists — use `rshield profiles edit {name}`.")

    ps.profiles[name] = Profile(name=name, base_profile=base, tag_actions={})
    if make_default:
        ps.default_name = name

    save_profiles(cfg.profiles_path, ps)
    console.print(
        f"[green]✓[/] created profile [bold]{name}[/] (base: [cyan]{base}[/])"
        + ("  ·  now the applied default" if ps.default_name == name else "")
    )

    if no_edit:
        console.print(f"[dim]edit per-tag rules: rshield profiles edit {name}[/]")
        return

    from .profile_editor import run_editor

    run_editor(cfg.profiles_path, ps, name)


# ── ledger (local PHI mappings — never on the platform) ───────────────────────
def _open_ledger_or_err():
    from . import pin_cache
    from .keystore import PassphraseError
    from .ledger import open_ledger

    cfg = load_config()
    # PIN cache (on by default): a successful PIN entry is reused for the next
    # few minutes across separate invocations, so you don't re-type it each time.
    # Tune with RS_PIN_TTL (seconds); RS_PIN_TTL=0 disables. `ledger lock` forgets.
    try:
        return cfg, open_ledger(cfg, remember_ttl=pin_cache.ttl_seconds())
    except PassphraseError as exc:
        _err(str(exc))  # e.g. "wrong ledger passphrase" — clean, no traceback
    except Exception as exc:  # noqa: BLE001
        _err(f"could not open the local ledger: {exc}")


@ledger_app.command("list")
def ledger_list(
    limit: int = typer.Option(20, "--limit", "-n", help="Show the most recent N studies"),
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Filter by patient / id / accession / alias"),
    show_all: bool = typer.Option(False, "--all", help="Show every study (may be large)"),
) -> None:
    """List anonymised studies with their original patient identity (newest first)."""
    from . import ledger_view as lv

    cfg, led = _open_ledger_or_err()
    total = led.count()
    if total == 0:
        console.print("[dim]Ledger is empty — no studies anonymised on this box yet.[/]")
        return

    if search:
        cap = total if show_all else max(limit, 200)
        rows = [r for r in led.iter_all() if lv.matches(r, search)][:cap]
        label = f"{len(rows)} match '{search}'"
    elif show_all:
        rows = list(led.iter_all())
        label = f"all {len(rows)}"
    else:
        rows = led.recent(limit=limit)
        label = f"newest {len(rows)}"

    console.print(lv.render_list(rows, total, label))
    console.print(
        "[dim]Detail: [/]rshield ledger show <alias>   "
        "[dim]·  Browse: [/]rshield ledger browse   "
        f"[dim]·  {total} total[/]"
    )


@ledger_app.command("show")
def ledger_show(
    alias: str = typer.Argument(..., help="alias_id or its short prefix (e.g. 3c15288c)"),
) -> None:
    """Show one study's full original→anonymised field mapping."""
    from . import ledger_view as lv
    from .profiles import load_profiles

    cfg, led = _open_ledger_or_err()
    try:
        row = led.get_by_prefix(alias)
    except ValueError as exc:
        _err(str(exc))
    if row is None:
        _err(f"no study found for alias {alias!r}")
    profile = load_profiles(cfg.profiles_path).default()
    header, table = lv.render_show(row, profile)
    console.print(header)
    console.print(table)


@ledger_app.command("count")
def ledger_count() -> None:
    """Print how many studies are recorded in the local ledger."""
    _cfg, led = _open_ledger_or_err()
    console.print(f"[bold]{led.count()}[/] studies in the local ledger")


@ledger_app.command("browse")
def ledger_browse(
    limit: int = typer.Option(1000, "--limit", "-n", help="Newest N studies loaded into the browser"),
) -> None:
    """Interactive full-screen browser: scroll + live filter, Enter to view a study."""
    from . import ledger_view as lv

    cfg, led = _open_ledger_or_err()
    lv.run_browser(cfg, limit, led)


@ledger_app.command("lock")
def ledger_lock() -> None:
    """Forget any cached PIN now (clears the cache before its TTL expires)."""
    from . import pin_cache

    cfg = load_config()
    if pin_cache.clear(cfg):
        console.print("[green]✓[/] cached PIN cleared — the next command will prompt again")
    else:
        console.print("[dim]no cached PIN to clear[/]")


# ── init ──────────────────────────────────────────────────────────────────────
@app.command()
def init(
    gateway_url: Optional[str] = typer.Option(None, help="Platform gateway base URL"),
    username: Optional[str] = typer.Option(None),
    org_id: Optional[str] = typer.Option(None, help="Organisation / site id"),
    pacs_host: Optional[str] = typer.Option(None, help="Hospital PACS host (for return-to-PACS)"),
    pacs_port: Optional[int] = typer.Option(None),
    pacs_ae: Optional[str] = typer.Option(None),
    edge_ae: Optional[str] = typer.Option(None, help="This edge's DICOM AE title"),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="Don't prompt"),
) -> None:
    """Write ~/.radiantshield/config.toml. Prompts for anything not passed.

    Most hospitals receive a pre-filled package from the platform's Edge Package
    form instead of running this — but `init` is handy for manual / dev setup.
    """
    cfg = load_config()

    def ask(label: str, current, opt):
        if opt is not None:
            return opt
        if non_interactive:
            return current
        ans = typer.prompt(label, default=str(current) if current is not None else "")
        return ans or current

    cfg.gateway_url = ask("Platform gateway URL", cfg.gateway_url, gateway_url)
    cfg.username = ask("Username", cfg.username, username)
    cfg.org_id = ask("Organisation / site id", cfg.org_id, org_id)
    cfg.pacs_host = ask("Hospital PACS host (blank to skip)", cfg.pacs_host or "", pacs_host) or None
    pport = ask("Hospital PACS port", cfg.pacs_port or "", pacs_port)
    cfg.pacs_port = int(pport) if str(pport).strip() else None
    cfg.pacs_ae = ask("Hospital PACS AE title", cfg.pacs_ae or "", pacs_ae) or None
    cfg.edge_ae = ask("Edge AE title", cfg.edge_ae, edge_ae)

    # DICOM AE titles are capped at 16 characters — fail fast here.
    for label, ae in (("edge", cfg.edge_ae), ("hospital PACS", cfg.pacs_ae)):
        if ae and len(ae) > 16:
            _err(f"{label} AE title {ae!r} exceeds the 16-character DICOM limit")

    path = cfg.save()
    console.print(f"[green]✓[/] Wrote config to [bold]{path}[/]")
    console.print("[dim]The PHI ledger key is generated locally on first use. "
                  "Set RS_PASSWORD, then run `rshield login`.[/]")


# ── login ─────────────────────────────────────────────────────────────────────
@app.command()
def login() -> None:
    """Obtain and cache a JWT from the gateway."""
    from . import auth

    cfg = load_config()
    try:
        auth.login(cfg, interactive=True)
    except auth.AuthError as exc:
        _err(str(exc))
    console.print(f"[green]✓[/] Logged in as [bold]{cfg.username}[/]; token cached.")


# ── doctor ────────────────────────────────────────────────────────────────────
@app.command()
def doctor() -> None:
    """Run the connectivity matrix (gateway, auth, C-ECHO to platform + PACS)."""
    cfg = load_config()
    table = Table(title="RadiantShield edge — connectivity")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    marks = {
        "ok": "[green]● ok[/]",
        "warn": "[yellow]● warn[/]",
        "fail": "[red]● fail[/]",
    }
    any_fail = False
    any_warn = False
    # Spinner covers the heavy import (pynetdicom) + the network C-ECHO probes.
    with console.status("[dim]Checking connectivity…[/]", spinner="dots", refresh_per_second=20):
        from . import provision

        results = provision.doctor(cfg)
    for check in results:
        any_fail = any_fail or check.status == "fail"
        any_warn = any_warn or check.status == "warn"
        table.add_row(check.name, marks.get(check.status, check.status), check.detail)
    # NOTE: burnt-in pixel redaction is verified at BUILD time by the CI
    # `selftest-pixels` gate (it actually OCRs + runs Presidio), so `doctor` no
    # longer pays the ~1-min OCR cold-start on every run.
    console.print(table)
    if any_warn and not any_fail:
        console.print(
            "[yellow]⚠[/]  Warnings are setup gaps, not failures — the edge can still run."
        )
    # Exit non-zero only on a real failure; warnings are fine for scripting.
    if any_fail:
        raise typer.Exit(code=1)


@app.command("selftest-pixels")
def selftest_pixels() -> None:
    """Verify burnt-in pixel redaction actually works in this build (no config/network).

    Exits 0 if the OCR→match→paint pipeline blacks out a known test image, 1 if not.
    Used by CI to fail any binary whose frozen OCR stack is silently non-functional.
    """
    from radiantshield_anonymiser import pixel_redaction_selftest

    # Pure-ASCII, no spinner: this gate runs in CI on a legacy Windows console
    # (cp1252) where ANY non-ASCII output (✓, the … ellipsis, the spinner glyphs)
    # raises UnicodeEncodeError and would crash the gate itself.
    console.print("Running pixel-redaction self-test...")
    st = pixel_redaction_selftest()
    if st.ok:
        console.print(f"[green]PASS[/] pixel redaction self-test [dim]({st.detail})[/]")
        return
    console.print(f"[red]FAIL[/] pixel redaction self-test - {st.detail}")
    raise typer.Exit(code=1)


# ── import ────────────────────────────────────────────────────────────────────
@import_app.command("dir")
def import_dir(
    path: Path = typer.Argument(..., exists=True, help="Directory or file of DICOM"),
    concurrency: int = typer.Option(DEFAULT_CONCURRENCY, help="Parallel studies"),
    rate: float = typer.Option(0.0, help="Max studies/min (0 = unlimited)"),
    dry_run: bool = typer.Option(False, help="Discover only; send nothing"),
    resume: Optional[str] = typer.Option(None, help="Resume an existing job id"),
) -> None:
    """Walk a filesystem tree and C-STORE each study to the platform."""
    from . import importer

    cfg = load_config()
    job_id = resume or _job_id("import")
    if not resume:
        disc = importer.discover(path)
        console.print(
            f"Discovered [bold]{len(disc.studies)}[/] studies "
            f"({disc.total_files} files, {disc.skipped} skipped) → job [bold]{job_id}[/]"
        )

    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(), TaskProgressColumn(), TimeElapsedColumn(), console=console,
    ) as prog:
        task = prog.add_task("Importing", total=None)

        def on_progress(event: str, data: dict) -> None:
            if event == "study_done":
                prog.advance(task, 1)

        from .keystore import PassphraseError
        try:
            summary = importer.run_import(
                cfg, job_id=job_id, source=None if resume else path, resume=bool(resume),
                concurrency=concurrency, rate_per_min=rate, dry_run=dry_run, progress=on_progress,
            )
        except PassphraseError as exc:
            _err(str(exc))  # wrong/missing ledger passphrase — clean, no traceback
        prog.update(task, total=summary.studies_total, completed=summary.confirmed + summary.failed)

    _print_summary("Import", summary.studies_total, summary.confirmed, summary.failed,
                   summary.skipped_confirmed, extra=f"{summary.files_sent} files sent")
    console.print(f"[dim]Resume with:[/] rshield import dir --resume {job_id} {path}")
    if summary.failed:
        raise typer.Exit(code=1)


@import_app.command("status")
def import_status(job_id: str = typer.Argument(...)) -> None:
    """Show the state breakdown of an import job."""
    cfg = load_config()
    from .manifest import Manifest

    try:
        m = Manifest.open(cfg.jobs_dir, job_id)
    except FileNotFoundError as exc:
        _err(str(exc))
    _print_state_table(job_id, m.summary())


# ── export ────────────────────────────────────────────────────────────────────
@export_app.command("download")
def export_download(
    status: Optional[str] = typer.Option(None, help="Filter by study status"),
    since: Optional[str] = typer.Option(None, help="Only studies created at/after this ISO ts"),
    out: Optional[Path] = typer.Option(None, help="Output directory"),
    concurrency: int = typer.Option(DEFAULT_CONCURRENCY),
    rate: float = typer.Option(0.0),
    resume: Optional[str] = typer.Option(None),
) -> None:
    """Download completed studies' DICOM ZIPs to disk."""
    _run_export("download", status=status, since=since, out=out,
                concurrency=concurrency, rate=rate, resume=resume)


@export_app.command("to-pacs")
def export_to_pacs(
    status: Optional[str] = typer.Option("restored", help="Filter by study status"),
    since: Optional[str] = typer.Option(None),
    concurrency: int = typer.Option(DEFAULT_CONCURRENCY),
    rate: float = typer.Option(0.0),
    resume: Optional[str] = typer.Option(None),
) -> None:
    """Download completed studies and C-STORE them to the hospital PACS."""
    _run_export("to-pacs", status=status, since=since, out=None,
                concurrency=concurrency, rate=rate, resume=resume)


def _run_export(mode, *, status, since, out, concurrency, rate, resume) -> None:
    from . import exporter

    cfg = load_config()
    job_id = resume or _job_id(f"export-{mode}")
    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(), TaskProgressColumn(), TimeElapsedColumn(), console=console,
    ) as prog:
        task = prog.add_task(f"Exporting ({mode})", total=None)

        def on_progress(event: str, data: dict) -> None:
            if event == "study_done":
                prog.advance(task, 1)

        try:
            summary = exporter.run_export(
                cfg, job_id=job_id, mode=mode, status=status, since=since, out_dir=out,
                resume=bool(resume), concurrency=concurrency, rate_per_min=rate, progress=on_progress,
            )
        except ValueError as exc:
            _err(str(exc))
        prog.update(task, total=summary.studies_total, completed=summary.confirmed + summary.failed)

    _print_summary(f"Export ({mode})", summary.studies_total, summary.confirmed,
                   summary.failed, summary.skipped_confirmed)
    console.print(f"[dim]Resume with:[/] rshield export {mode} --resume {job_id}")
    if summary.failed:
        raise typer.Exit(code=1)


# ── agent ─────────────────────────────────────────────────────────────────────
def _print_startup_notice() -> None:
    """One-time, pre-PIN heads-up that the agent takes ~1 min to be ready.

    Printed before the ledger PIN prompt so the operator knows the upcoming
    pause (on-device OCR/PII model load) is expected — not a hang. Only shown
    when the burnt-in pixel stack is actually present (the slim build skips it)."""
    try:
        # Cheap presence check — must NOT trigger the heavy native import here
        # (that would block before the PIN prompt). is_installed uses find_spec.
        from radiantshield_anonymiser import pixel_redaction_installed
        if not pixel_redaction_installed():
            return
    except Exception:  # noqa: BLE001
        return
    from rich.panel import Panel

    body = Table.grid(padding=(0, 1))
    body.add_column()
    body.add_row("[bold]First the edge loads its on-device redaction models[/] "
                 "[dim](OCR + PII)[/].")
    body.add_row("[yellow]This takes up to ~1 minute[/] and happens once per start — "
                 "studies received")
    body.add_row("in the meantime are [bold]queued[/], not dropped, and process as soon "
                 "as it's ready.")
    console.print(Panel(
        body,
        title="[bold cyan]●[/] [bold]Starting the RadiantShield edge agent[/]",
        border_style="cyan", expand=True, padding=(1, 2),
    ))


def _run_agent(
    listen_port: int = DEFAULT_EDGE_LISTEN_PORT,
    ae: str = DEFAULT_EDGE_AE,
    stow_port: Optional[int] = None,
    relay_results: bool = False,
    verbose: bool = False,
) -> None:
    """Start the resident relay agent and block until Ctrl-C."""
    cfg = load_config()
    _configure_agent_logging(verbose)

    # Local-upload mode: no PACS C-STORE listener — watch a folder instead.
    if getattr(cfg, "input_source", "pacs") == "local":
        from . import watcher
        from rich.panel import Panel

        info = Table.grid(padding=(0, 2))
        info.add_column(style="dim", justify="right")
        info.add_column()
        info.add_row("source", "[bold cyan]local folder[/]")
        info.add_row("watching", f"[bold]{cfg.watch_folder or '(not configured)'}[/]")
        info.add_row("stop", "[dim]Ctrl-C[/]")
        console.print(Panel(
            info,
            title="[bold green]●[/] [bold]RadiantShield edge — local upload[/]",
            border_style="green", expand=True, padding=(1, 2),
        ))
        try:
            watcher.run_watch(cfg, verbose=verbose)
        except ValueError as exc:
            _err(str(exc))
        return

    from . import agent as agent_mod
    from .display import AgentDisplay, AssociationTracker

    # In verbose mode skip the Live display — plain log output is more useful
    # for debugging. In normal mode always use the live display; PyInstaller
    # frozen binaries don't reliably report is_terminal so we don't gate on it.
    use_live = not verbose

    tracker = AssociationTracker() if use_live else None

    # Heads-up BEFORE the PIN prompt so the ~1-min model load that follows reads
    # as expected, not a hang. Shown in both live and verbose modes.
    _print_startup_notice()

    with console.status("[dim]Starting edge agent…[/]", spinner="dots", refresh_per_second=20):
        a = agent_mod.Agent(
            cfg, listen_port=listen_port, edge_ae=ae,
            stow_port=stow_port, relay_results=relay_results,
            tracker=tracker,
        )

    from .keystore import PassphraseError

    if use_live:
        display = AgentDisplay(
            console, tracker,
            listen_port=listen_port, ae=ae,
        )
        # start() opens the ledger (PIN prompt) and binds the SCP port.
        # The Live display must NOT be active during PIN entry — it would
        # fight with the interactive prompt and render duplicate panels.
        # Start first, then enter the Live context for the main loop only.
        #
        # NOTE: warmup is deliberately NOT started before this. The model IMPORT
        # is native (onnxruntime/spaCy) and holds the GIL with no yield points, so
        # starting it pre-PIN would block the main thread and the PIN prompt would
        # not appear for ~40s (a blank screen). We show the PIN prompt instantly,
        # then warm up after — with a clear "starting up" banner — so the wait is
        # communicated, not a freeze.
        try:
            a.start()
        except PassphraseError as exc:
            _err(str(exc))
            return
        # Uptime starts NOW — PIN entered, SCP bound and ready.
        tracker.mark_started()
        try:
            with display:
                # Warmup runs AFTER the PIN prompt, inside the live context, so the
                # display is up immediately and the header shows the "starting up"
                # banner (with elapsed timer) while the GIL-heavy load runs. Studies
                # received during warmup queue and process the moment it finishes.
                a.start_pixel_warmup_background()
                try:
                    # wait() releases the GIL and is interruptible by SIGINT
                    a._stop.wait()
                except KeyboardInterrupt:
                    pass
            # display is torn down first (terminal restored) before SCP shutdown
        finally:
            a.stop()
            if a._scp is not None:
                display.print_final_summary(a.stats)
    else:
        # Verbose / non-tty fallback — print the startup panel then run.
        from rich.panel import Panel

        info = Table.grid(padding=(0, 2))
        info.add_column(style="dim", justify="right")
        info.add_column()
        info.add_row("listening", f"[bold]0.0.0.0:{listen_port}[/]  ·  AE [bold cyan]{ae}[/]")
        if stow_port:
            info.add_row("STOW-RS", f"[bold]0.0.0.0:{stow_port}[/]")
        info.add_row(
            "return → PACS",
            f"[magenta]{cfg.pacs_ae}[/]@{cfg.pacs_host}:{cfg.pacs_port}"
            if cfg.pacs_host else "[dim]not configured[/]",
        )
        info.add_row(
            "forward → AI",
            f"[magenta]{cfg.ai_dest_ae}[/]@{cfg.ai_dest_host}:{cfg.ai_dest_port} "
            f"[dim]({cfg.ai_transport})[/]"
            if cfg.ai_transport != "none" else "[dim]disabled[/]",
        )
        info.add_row("stop", "[dim]Ctrl-C[/]")
        console.print(Panel(
            info,
            title="[bold green]●[/] [bold]RadiantShield edge agent[/]",
            border_style="green", expand=True, padding=(1, 2),
        ))
        try:
            # PIN prompt + bind SCP. Warmup was already kicked off pre-PIN (in
            # parallel with PIN entry), so by now it may already be done.
            a.start()
            # Wait for the (possibly already-finished) warmup under a clear spinner
            # so verbose mode isn't a worse first-run experience than live mode
            # (cold-loading silently on study 1).
            if not a._pixel_models_ready():
                with console.status(
                    "[yellow]Loading on-device redaction models (one-time, ~1 min)…[/] "
                    "[dim]studies received now are queued until ready[/]",
                    spinner="dots", refresh_per_second=20,
                ):
                    a.warmup_pixel_models_blocking()
            console.print("[green]✓[/] [bold]Edge agent ready[/] — processing studies")
            try:
                while not a._stop.is_set():
                    a._stop.wait(0.5)
            except KeyboardInterrupt:
                pass
        except PassphraseError as exc:
            _err(str(exc))
        finally:
            a.stop()
            if a._scp is not None:
                s = a.stats
                console.print(
                    f"\n[dim]stopped[/]  ·  anonymised [green]{s['anonymised']}[/] · "
                    f"blocked [yellow]{s['blocked']}[/] · failed [red]{s['failed']}[/]  ·  "
                    f"results out [green]{s['relayed_out']}[/]/[red]{s['relayed_out_failed']}[/]"
                )


@agent_app.callback(invoke_without_command=True)
def agent_default(ctx: typer.Context) -> None:
    """Edge relay agent — anonymise locally, relay to AI (long-running)."""
    # Back-compat: bare `rshield agent` still launches the agent with defaults.
    # The canonical form is `rshield agent start` (mirrors `gate start`); pass
    # flags there. A subcommand (start) bypasses this and runs on its own.
    if ctx.invoked_subcommand is None:
        console.print("[dim]tip: prefer [bold]rshield agent start[/] (bare `agent` still works)[/]")
        _run_agent()


@agent_app.command("start")
def agent_start(
    listen_port: int = typer.Option(DEFAULT_EDGE_LISTEN_PORT, help="C-STORE SCP listen port"),
    ae: str = typer.Option(DEFAULT_EDGE_AE, help="Edge AE title"),
    stow_port: Optional[int] = typer.Option(None, help=f"Enable STOW-RS on this port (e.g. {DEFAULT_STOW_PORT})"),
    relay_results: bool = typer.Option(False, "--relay-results", help="Poll + push results back to PACS"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show full DICOM/HTTP protocol logs"),
) -> None:
    """Run the resident relay agent (Ctrl-C to stop)."""
    _run_agent(listen_port, ae, stow_port, relay_results, verbose)


# ── gate ──────────────────────────────────────────────────────────────────────
@gate_app.command("start")
def gate_start(
    port: int = typer.Option(0, help="Gate listen port (0 = use value from config)"),
    ae: str = typer.Option("", help="Gate AE title (empty = use value from config)"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show full DICOM protocol logs"),
) -> None:
    """Run the Assurance Gate (Ctrl-C to stop).

    Listens for C-STORE associations on a separate port/AE from the anonymisation
    agent.  Each study received is checked for residual PHI; pass/fail verdicts are
    posted to the dashboard.

    The gate AE title and port default to whatever was baked into this edge's
    config at install time (gate_ae / gate_port).  Pass --ae or --port to override.
    """
    cfg = load_config()

    if not cfg.mode_gate:
        console.print(
            "[yellow]⚠[/]  The Assurance Gate was not enabled for this edge installation.\n"
            "    Re-generate the edge package from the dashboard with the "
            "[bold]Assurance Gate[/] checkbox ticked."
        )
        raise typer.Exit(code=1)

    _configure_agent_logging(verbose)

    gate_ae   = ae   or cfg.gate_ae
    gate_port = port or cfg.gate_port

    from . import gate as gate_mod

    g = gate_mod.AssuranceGate(cfg, gate_ae=gate_ae, gate_port=gate_port)

    from rich.panel import Panel

    info = Table.grid(padding=(0, 2))
    info.add_column(style="dim", justify="right")
    info.add_column()
    info.add_row("listening", f"[bold]0.0.0.0:{gate_port}[/]  ·  AE [bold cyan]{gate_ae}[/]")
    info.add_row("reports to", f"[dim]{cfg.gateway_url.rstrip('/')}/cli/gate/result[/]")
    info.add_row("stop", "[dim]Ctrl-C[/]")
    console.print(Panel(
        info,
        title="[bold violet]●[/] [bold]RadiantShield Assurance Gate[/]",
        border_style="violet",
        expand=True,
        padding=(1, 2),
    ))

    try:
        g.run_forever()
    finally:
        s = g.stats
        console.print(
            f"\n[dim]stopped[/]  ·  "
            f"pass [green]{s['pass']}[/]  ·  "
            f"fail [red]{s['fail']}[/]  ·  "
            f"errors [yellow]{s['errors']}[/]"
        )


# ── provision ─────────────────────────────────────────────────────────────────
@provision_app.command("destination")
def provision_destination(
    name: str = typer.Option(...),
    ae_title: str = typer.Option(...),
    host: str = typer.Option(...),
    port: int = typer.Option(...),
) -> None:
    """Create a C-STORE AI destination."""
    from . import provision

    cfg = load_config()
    try:
        dest = provision.create_cstore_destination(cfg, name=name, ae_title=ae_title, host=host, port=port)
    except provision.ApiError as exc:
        _err(str(exc))
    console.print(f"[green]✓[/] Created destination id=[bold]{dest.get('id')}[/]")


@provision_app.command("rule")
def provision_rule(
    name: str = typer.Option(...),
    destination_id: int = typer.Option(...),
    profile_id: Optional[int] = typer.Option(None),
    return_ae: Optional[str] = typer.Option(None, help="result_return_ae_override AE"),
    return_host: Optional[str] = typer.Option(None),
    return_port: Optional[int] = typer.Option(None),
    assurance: bool = typer.Option(False),
) -> None:
    """Create a catch-all routing rule (optionally with result-return override)."""
    from . import provision

    cfg = load_config()
    rr = None
    if return_ae and return_host and return_port:
        rr = {"ae_title": return_ae, "host": return_host, "port": return_port}
    try:
        rule = provision.create_routing_rule(
            cfg, name=name, destination_id=destination_id, profile_id=profile_id,
            result_return=rr, assurance=assurance,
        )
    except provision.ApiError as exc:
        _err(str(exc))
    console.print(f"[green]✓[/] Created rule id=[bold]{rule.get('id')}[/]")


@provision_app.command("list")
def provision_list(
    what: str = typer.Argument(..., help="destinations | rules | profiles"),
) -> None:
    """List destinations, routing rules, or profiles."""
    from . import provision

    cfg = load_config()
    try:
        if what == "destinations":
            rows = provision.list_destinations(cfg)
            _print_kv_table("Destinations", rows, ("id", "name", "protocol", "ae_title", "host", "port"))
        elif what == "rules":
            rows = provision.list_routing_rules(cfg)
            _print_kv_table("Routing rules", rows, ("id", "name", "priority", "destination_id", "enabled"))
        elif what == "profiles":
            rows = provision.list_profiles(cfg)
            _print_kv_table("Profiles", rows, ("id", "name"))
        else:
            _err("what must be one of: destinations, rules, profiles")
    except provision.ApiError as exc:
        _err(str(exc))


@provision_app.command("delete")
def provision_delete(
    what: str = typer.Argument(..., help="destination | rule"),
    item_id: int = typer.Argument(...),
) -> None:
    """Delete a destination or routing rule by id."""
    from . import provision

    cfg = load_config()
    try:
        if what == "destination":
            provision.delete_destination(cfg, item_id)
        elif what == "rule":
            provision.delete_routing_rule(cfg, item_id)
        else:
            _err("what must be 'destination' or 'rule'")
    except provision.ApiError as exc:
        _err(str(exc))
    console.print(f"[green]✓[/] Deleted {what} {item_id}")


# ── rendering helpers ─────────────────────────────────────────────────────────
def _print_summary(label, total, confirmed, failed, skipped, extra: str | None = None) -> None:
    parts = [
        f"[bold]{label} complete[/]",
        f"{confirmed} confirmed",
        f"{failed} failed",
        f"{skipped} already done",
        f"{total} total",
    ]
    if extra:
        parts.append(extra)
    colour = "green" if failed == 0 else "yellow"
    console.print(f"[{colour}]●[/] " + "  ·  ".join(parts))


def _print_state_table(job_id: str, counts: dict) -> None:
    table = Table(title=f"Job {job_id}")
    table.add_column("State")
    table.add_column("Count", justify="right")
    for state, n in sorted(counts.items()):
        table.add_row(state, str(n))
    console.print(table)


def _print_kv_table(title: str, rows: list[dict], cols: tuple[str, ...]) -> None:
    table = Table(title=title)
    for c in cols:
        table.add_column(c)
    for r in rows:
        table.add_row(*(str(r.get(c, "")) for c in cols))
    console.print(table)


def run() -> None:
    """Top-level entry point. Wraps the Typer app so Ctrl-C (SIGINT) always
    exits cleanly — a single friendly line and exit code 130 — instead of
    dumping a traceback, for *any* command (agent, doctor, import, …)."""
    try:
        app()
    except KeyboardInterrupt:
        # Print to stderr without Rich markup machinery (which itself can be
        # mid-teardown); keep it minimal and never re-raise.
        try:
            console.print("\n[dim]interrupted — exiting[/]")
        except Exception:  # noqa: BLE001 — console may be unusable during shutdown
            pass
        raise SystemExit(130) from None


if __name__ == "__main__":
    run()
