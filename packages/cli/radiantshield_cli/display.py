"""Live terminal display for the resident edge agent.

Replaces the flat log stream with a structured, real-time Rich UI:

  ┌─ header panel ──────────────────────────────────────────────┐
  │  uptime · global counters                                   │
  └─────────────────────────────────────────────────────────────┘
  ┌─ Batch #N (active) ─────────────────────────────────────────┐
  │  batch progress bar                                         │
  │  ┌─ Study: CT · 500 files ──────────────────────────────┐  │
  │  │  per-study progress bar · status line                │  │
  │  └──────────────────────────────────────────────────────┘  │
  └─────────────────────────────────────────────────────────────┘
  ┌─ Batch #N-1 (complete, collapsed) ─────────────────────────┐
  │  100% · 3 studies · 00:01:05                               │
  └─────────────────────────────────────────────────────────────┘
  ┌─ Log ───────────────────────────────────────────────────────┐
  │  scrolling important events only                            │
  └─────────────────────────────────────────────────────────────┘

Architecture notes:
- AssociationTracker holds all mutable state; it is updated from the
  agent's threads and is thread-safe via a simple Lock.
- AgentDisplay owns the Rich Live context and re-renders from the
  tracker on every refresh tick (4 Hz).
- All Python logging is redirected into a RichLog widget inside the
  Live display so log writes don't tear the panel layout.
- verbose=True bypasses the Live display entirely and falls back to
  the plain RichHandler output (useful for debugging).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Callable

from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.logging import RichHandler
from rich.markup import escape
from rich.padding import Padding
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.rule import Rule
from rich.table import Table
from rich.text import Text


# ── Study stages ─────────────────────────────────────────────────────────────

class StudyStage(Enum):
    WAITING    = auto()
    RECEIVING  = auto()   # C-STORE association open, files arriving
    ANONYMISING = auto()
    UPLOADING  = auto()
    FORWARDING = auto()
    DONE       = auto()   # clean success
    BLOCKED    = auto()   # residual PHI
    FAILED     = auto()


_STAGE_LABEL: dict[StudyStage, str] = {
    StudyStage.WAITING:     "[dim]Waiting[/]",
    StudyStage.RECEIVING:   "[cyan]Receiving…[/]",
    StudyStage.ANONYMISING: "[yellow]Anonymising…[/]",
    StudyStage.UPLOADING:   "[yellow]Uploading…[/]",
    StudyStage.FORWARDING:  "[yellow]Forwarding to AI…[/]",
    StudyStage.DONE:        "[green]✓ Anonymised · Uploaded[/]",
    StudyStage.BLOCKED:     "[red]✗ Blocked — residual PHI detected[/]",
    StudyStage.FAILED:      "[red]✗ Failed — see log[/]",
}

_STAGE_LABEL_FORWARDED = "[green]✓ Anonymised · Forwarded to AI[/]"
_STAGE_LABEL_REVIEW    = "[yellow]✓ Anonymised · Pending review[/]"


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class StudyState:
    study_uid: str          # truncated for display
    modality: str | None
    total_files: int
    # progress counters updated by callbacks
    anon_done: int = 0      # files anonymised so far
    stage: StudyStage = StudyStage.WAITING
    alias_id: str | None = None
    forwarded: bool = False
    pending_review: bool = False
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None

    @property
    def elapsed(self) -> float:
        end = self.ended_at or time.monotonic()
        return end - self.started_at

    @property
    def done(self) -> bool:
        return self.stage in (StudyStage.DONE, StudyStage.BLOCKED, StudyStage.FAILED)


@dataclass
class AssociationState:
    assoc_id: int           # sequence number (1, 2, 3…)
    source_ae: str
    total_files: int        # sum of all studies' file counts
    studies: list[StudyState] = field(default_factory=list)
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None

    @property
    def elapsed(self) -> float:
        end = self.ended_at or time.monotonic()
        return end - self.started_at

    @property
    def files_done(self) -> int:
        return sum(s.anon_done for s in self.studies)

    @property
    def complete(self) -> bool:
        return bool(self.studies) and all(s.done for s in self.studies)

    @property
    def study_count(self) -> int:
        return len(self.studies)


class AssociationTracker:
    """Thread-safe state store for all associations the agent has seen.

    Updated by the agent's worker threads; read by the display thread.
    All public methods acquire self._lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._assocs: list[AssociationState] = []
        self._assoc_seq = 0
        self.global_anonymised = 0
        self.global_blocked = 0
        self.global_failed = 0
        self.started_at = time.monotonic()

    # ── association lifecycle ─────────────────────────────────────────────────

    def begin_association(self, source_ae: str, total_files: int) -> int:
        """Register a new incoming association. Returns its assoc_id."""
        with self._lock:
            self._assoc_seq += 1
            seq = self._assoc_seq
            self._assocs.append(AssociationState(
                assoc_id=seq, source_ae=source_ae, total_files=total_files,
            ))
        return seq

    def end_association(self, assoc_id: int) -> None:
        with self._lock:
            a = self._find(assoc_id)
            if a:
                a.ended_at = time.monotonic()

    # ── study lifecycle ───────────────────────────────────────────────────────

    def add_study(self, assoc_id: int, study_uid: str,
                  modality: str | None, total_files: int) -> None:
        with self._lock:
            a = self._find(assoc_id)
            if a is None:
                return
            uid_short = study_uid[-12:] if len(study_uid) > 12 else study_uid
            a.studies.append(StudyState(
                study_uid=uid_short, modality=modality,
                total_files=total_files, stage=StudyStage.WAITING,
            ))

    def set_study_stage(self, assoc_id: int, study_uid_short: str,
                        stage: StudyStage, *,
                        alias_id: str | None = None,
                        forwarded: bool = False,
                        pending_review: bool = False) -> None:
        with self._lock:
            s = self._find_study(assoc_id, study_uid_short)
            if s is None:
                return
            s.stage = stage
            if alias_id:
                s.alias_id = alias_id
            if forwarded:
                s.forwarded = True
            if pending_review:
                s.pending_review = True
            if stage in (StudyStage.DONE, StudyStage.BLOCKED, StudyStage.FAILED):
                s.ended_at = time.monotonic()
                if stage == StudyStage.DONE:
                    self.global_anonymised += 1
                elif stage == StudyStage.BLOCKED:
                    self.global_blocked += 1
                elif stage == StudyStage.FAILED:
                    self.global_failed += 1

    def update_anon_progress(self, assoc_id: int, study_uid_short: str,
                             files_done: int) -> None:
        with self._lock:
            s = self._find_study(assoc_id, study_uid_short)
            if s:
                s.anon_done = files_done

    # ── snapshot for rendering (no lock held during render) ──────────────────

    def snapshot(self) -> tuple[list[AssociationState], dict]:
        with self._lock:
            import copy
            assocs = copy.deepcopy(self._assocs)
            stats = {
                "anonymised": self.global_anonymised,
                "blocked": self.global_blocked,
                "failed": self.global_failed,
                "uptime": time.monotonic() - self.started_at,
            }
        return assocs, stats

    # ── internal helpers ──────────────────────────────────────────────────────

    def _find(self, assoc_id: int) -> AssociationState | None:
        for a in self._assocs:
            if a.assoc_id == assoc_id:
                return a
        return None

    def _find_study(self, assoc_id: int, uid_short: str) -> StudyState | None:
        a = self._find(assoc_id)
        if a is None:
            return None
        for s in a.studies:
            if s.study_uid == uid_short:
                return s
        return None


# ── Rich rendering ────────────────────────────────────────────────────────────

def _fmt_elapsed(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _bar(done: int, total: int, width: int = 36) -> Text:
    """Render a plain-text progress bar with percentage."""
    pct = done / total if total else 0.0
    filled = int(pct * width)
    empty = width - filled
    bar = Text()
    bar.append("█" * filled, style="green")
    bar.append("░" * empty, style="dim")
    bar.append(f"  {pct * 100:5.1f}%", style="bold")
    return bar


def _render_study(s: StudyState) -> Panel:
    mod = s.modality or "??"
    title_text = (
        f"[bold]{mod}[/]  ·  [dim]{s.total_files} file(s)[/]"
        + (f"  ·  alias [yellow]{s.alias_id[:8]}[/]" if s.alias_id else "")
    )

    grid = Table.grid(padding=(0, 1))
    grid.add_column(ratio=1)

    # Progress bar row
    if s.done:
        bar = _bar(s.total_files, s.total_files)
    else:
        bar = _bar(s.anon_done, s.total_files)
    grid.add_row(bar)

    # Status line
    if s.done:
        if s.stage == StudyStage.DONE:
            if s.forwarded:
                label = _STAGE_LABEL_FORWARDED
            elif s.pending_review:
                label = _STAGE_LABEL_REVIEW
            else:
                label = _STAGE_LABEL[StudyStage.DONE]
        else:
            label = _STAGE_LABEL[s.stage]
        elapsed = f"[dim]{_fmt_elapsed(s.elapsed)}[/]"
        row_table = Table.grid(padding=(0, 2))
        row_table.add_column()
        row_table.add_column()
        row_table.add_row(Text.from_markup(label), Text.from_markup(elapsed))
        grid.add_row(row_table)
    else:
        grid.add_row(Text.from_markup(_STAGE_LABEL.get(s.stage, "")))

    border = "green" if s.stage == StudyStage.DONE else (
        "red" if s.stage in (StudyStage.BLOCKED, StudyStage.FAILED) else "dim"
    )
    return Panel(grid, title=title_text, border_style=border,
                 padding=(0, 1), expand=True)


def _render_association_active(a: AssociationState) -> Panel:
    total = a.total_files or 1
    done = a.files_done

    content_parts = []

    # Batch-level progress bar
    bar_table = Table.grid(padding=(0, 1))
    bar_table.add_column(no_wrap=True)
    bar_table.add_column(ratio=1)
    bar_table.add_column(no_wrap=True)
    bar_table.add_row(
        "[dim]Batch[/]",
        _bar(done, total),
        f"[dim]{done} / {total}[/]",
    )
    content_parts.append(bar_table)
    content_parts.append(Text(""))  # spacer

    # Per-study panels
    for s in a.studies:
        content_parts.append(Padding(_render_study(s), pad=(0, 0, 1, 0)))

    title = (
        f"[bold cyan]Batch #{a.assoc_id}[/]  ·  "
        f"from [magenta]{escape(a.source_ae)}[/]  ·  "
        f"[dim]{a.total_files} file(s)[/]  ·  "
        f"[dim]{_fmt_elapsed(a.elapsed)}[/]"
    )
    return Panel(Group(*content_parts), title=title,
                 border_style="cyan", padding=(1, 2), expand=True)


def _render_association_complete(a: AssociationState) -> Panel:
    ok = sum(1 for s in a.studies if s.stage == StudyStage.DONE)
    blocked = sum(1 for s in a.studies if s.stage == StudyStage.BLOCKED)
    failed = sum(1 for s in a.studies if s.stage == StudyStage.FAILED)

    parts = [_bar(a.total_files, a.total_files)]
    summary_parts = [f"[green]{ok} anonymised[/]"]
    if blocked:
        summary_parts.append(f"[red]{blocked} blocked[/]")
    if failed:
        summary_parts.append(f"[red]{failed} failed[/]")
    summary_parts.append(f"[dim]{_fmt_elapsed(a.elapsed)}[/]")

    row = Table.grid(padding=(0, 2))
    row.add_column(ratio=1)
    row.add_column(no_wrap=True)
    row.add_row(_bar(a.total_files, a.total_files),
                Text.from_markup("  ·  ".join(summary_parts)))

    any_bad = blocked or failed
    title = (
        f"[bold {'red' if any_bad else 'green'}]Batch #{a.assoc_id}[/]  ·  "
        f"from [magenta]{escape(a.source_ae)}[/]  ·  "
        f"{a.total_files} file(s)  "
        f"{'[red]✗ issues[/]' if any_bad else '[green]✓ complete[/]'}"
    )
    return Panel(row, title=title,
                 border_style="green" if not any_bad else "red",
                 padding=(0, 2), expand=True)


def _render_header(stats: dict, listen_port: int, ae: str) -> Panel:
    uptime = _fmt_elapsed(stats["uptime"])
    grid = Table.grid(padding=(0, 3))
    grid.add_column(style="dim", justify="right")
    grid.add_column()
    grid.add_column(style="dim", justify="right")
    grid.add_column()
    grid.add_row(
        "listening", f"[bold]0.0.0.0:{listen_port}[/]  ·  AE [bold cyan]{ae}[/]",
        "uptime", f"[bold]{uptime}[/]",
    )
    grid.add_row(
        "anonymised", f"[green bold]{stats['anonymised']}[/]",
        "blocked", f"[{'red' if stats['blocked'] else 'dim'}]{stats['blocked']}[/]",
    )
    if stats["failed"]:
        grid.add_row("failed", f"[red bold]{stats['failed']}[/]", "", "")
    return Panel(grid,
                 title="[bold green]●[/] [bold]RadiantShield Edge Agent[/]",
                 border_style="green", padding=(0, 2), expand=True)


# ── Log handler that writes into a RichLog widget ─────────────────────────────

class _LiveLogHandler(logging.Handler):
    """Routes log records into the scrolling log panel inside the Live display."""

    def __init__(self, console: Console) -> None:
        super().__init__()
        self._console = console
        self._records: list[str] = []
        self._lock = threading.Lock()
        self._max = 120  # keep last N lines

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            ts = time.strftime("%H:%M:%S", time.localtime(record.created))
            level_style = {
                "WARNING": "yellow",
                "ERROR": "red",
                "CRITICAL": "bold red",
            }.get(record.levelname, "dim")
            line = f"[dim]{ts}[/]  [{level_style}]{escape(msg)}[/{level_style}]"
            with self._lock:
                self._records.append(line)
                if len(self._records) > self._max:
                    self._records = self._records[-self._max:]
        except Exception:  # noqa: BLE001
            pass

    def render_panel(self, lines: int = 8) -> Panel:
        with self._lock:
            recent = self._records[-lines:]
        content = Text.from_markup("\n".join(recent)) if recent else Text(
            "No events yet.", style="dim"
        )
        return Panel(content, title="[dim]Log[/]", border_style="dim",
                     padding=(0, 2), expand=True)


# ── AgentDisplay ──────────────────────────────────────────────────────────────

# How many completed batches to keep expanded vs collapsed
_MAX_ACTIVE_SHOWN = 3
_MAX_COMPLETE_SHOWN = 2


class AgentDisplay:
    """Owns the Rich Live context and renders the full agent UI.

    Usage::

        display = AgentDisplay(console, tracker, listen_port=11119, ae="RS_EDGE")
        with display:
            agent.run_forever()
        display.print_final_summary()
    """

    def __init__(
        self,
        console: Console,
        tracker: AssociationTracker,
        *,
        listen_port: int,
        ae: str,
        refresh_per_second: int = 4,
    ) -> None:
        self._console = console
        self._tracker = tracker
        self._listen_port = listen_port
        self._ae = ae
        self._refresh = refresh_per_second
        self._log_handler = _LiveLogHandler(console)
        self._live: Live | None = None

    # ── context manager ───────────────────────────────────────────────────────

    def __enter__(self) -> "AgentDisplay":
        self._install_log_handler()
        self._live = Live(
            self._render(),
            console=self._console,
            refresh_per_second=self._refresh,
            vertical_overflow="visible",
        )
        self._live.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        if self._live:
            self._live.__exit__(*exc)
            self._live = None
        self._remove_log_handler()

    def refresh(self) -> None:
        """Force a re-render (called by the agent after a state change)."""
        if self._live:
            self._live.update(self._render())

    # ── rendering ─────────────────────────────────────────────────────────────

    def _render(self):
        assocs, stats = self._tracker.snapshot()
        parts = []

        # Header
        parts.append(Padding(
            _render_header(stats, self._listen_port, self._ae),
            pad=(0, 0, 1, 0),
        ))

        # Split into active / complete
        active = [a for a in assocs if not a.complete]
        complete = [a for a in assocs if a.complete]

        # Show most recent active batches
        for a in active[-_MAX_ACTIVE_SHOWN:]:
            parts.append(Padding(_render_association_active(a), pad=(0, 0, 1, 0)))

        # Show most recent complete batches (collapsed)
        for a in complete[-_MAX_COMPLETE_SHOWN:]:
            parts.append(Padding(_render_association_complete(a), pad=(0, 0, 1, 0)))

        # Log panel (last 6 lines)
        parts.append(self._log_handler.render_panel(lines=6))

        return Group(*parts)

    # ── log plumbing ──────────────────────────────────────────────────────────

    def _install_log_handler(self) -> None:
        self._log_handler.setFormatter(logging.Formatter("%(message)s"))
        root = logging.getLogger()
        # Remove existing handlers that write to stderr (would tear the Live panel)
        for h in list(root.handlers):
            if isinstance(h, (logging.StreamHandler, RichHandler)):
                root.removeHandler(h)
        root.addHandler(self._log_handler)

    def _remove_log_handler(self) -> None:
        logging.getLogger().removeHandler(self._log_handler)

    # ── final summary ─────────────────────────────────────────────────────────

    def print_final_summary(self, stats: dict) -> None:
        self._console.print(
            f"\n[dim]stopped[/]  ·  "
            f"anonymised [green]{stats['anonymised']}[/]  ·  "
            f"blocked [{'red' if stats['blocked'] else 'dim'}]{stats['blocked']}[/]  ·  "
            f"failed [{'red' if stats['failed'] else 'dim'}]{stats['failed']}[/]"
        )
