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
from dataclasses import dataclass, field, replace
from enum import Enum, auto

from rich.box import ROUNDED
from rich.console import Console, Group
from rich.live import Live
from rich.logging import RichHandler
from rich.markup import escape
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


# ── Palette ───────────────────────────────────────────────────────────────────
# A restrained, modern palette: a single teal accent, soft slate for chrome,
# success/error kept muted (no neon fills). The goal is calm and premium, not
# a wall of green.
_ACCENT       = "#4ec9b0"   # teal/mint accent
_ACCENT_DIM   = "#2d7d6e"   # dimmer teal for inactive chrome
_CHROME       = "#3a4048"   # slate grey for borders/rules
_TEXT_DIM     = "#7d8590"   # muted label text
_OK           = "#7ee787"   # soft green (used sparingly, never as a fill)
_WARN         = "#e3b341"   # amber
_BAD          = "#f85149"   # red
_BAR_FILL     = "#4ec9b0"   # teal bar fill
_BAR_TRACK    = "#2a2f36"   # near-invisible track

_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"  # braille spinner frames for the warming banner

# Grace window for a forwarded study's AI result to come back before its batch is
# allowed to collapse anyway (prevents a never-returning result pinning the active
# panel forever). 30 min is generous for slow AI vendors yet bounds the display.
_AI_RESULT_TIMEOUT = 30 * 60.0  # seconds

# Cap on retained associations. A resident agent runs for days over thousands of
# studies; without a cap the tracker grows unbounded and snapshot() (4 Hz) copies
# the whole history every tick. We keep only the most recent N — the display only
# ever shows a handful, and the alias index keeps return-half matching working for
# anything still retained.
_MAX_RETAINED_ASSOCS = 200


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
    StudyStage.WAITING:     f"[{_TEXT_DIM}]· waiting[/]",
    StudyStage.RECEIVING:   f"[{_ACCENT}]↻ receiving[/]",
    StudyStage.ANONYMISING: f"[{_WARN}]↻ anonymising[/]",
    StudyStage.UPLOADING:   f"[{_WARN}]↑ uploading[/]",
    StudyStage.FORWARDING:  f"[{_WARN}]→ forwarding to AI[/]",
    StudyStage.DONE:        f"[{_OK}]✓ anonymised · uploaded[/]",
    StudyStage.BLOCKED:     f"[{_BAD}]✗ blocked · residual PHI[/]",
    StudyStage.FAILED:      f"[{_BAD}]✗ failed · see log[/]",
}

_STAGE_LABEL_FORWARDED = f"[{_OK}]✓ anonymised · forwarded to AI[/]"
_STAGE_LABEL_REVIEW    = f"[{_WARN}]✓ anonymised · pending review[/]"


# ── End-to-end pipeline steps (the 6-stage stepper shown per study) ───────────

class PipeStep(Enum):
    RECEIVED   = 0   # files arrived from the PACS
    ANONYMISED = 1   # PHI scrubbed + uploaded to platform
    FORWARDED  = 2   # anonymised study sent to the AI vendor
    AI_RESULT  = 3   # AI result (SR/SEG/GSPS) came back to the edge
    REIDENT    = 4   # original PHI re-injected locally
    RETURNED   = 5   # re-identified result delivered to the hospital PACS


# Short labels under each node in the stepper.
_PIPE_LABELS = ["Received", "Anonymised", "Forwarded", "AI Results",
                "Re-identified", "Returned"]


class StepState(Enum):
    PENDING = 0
    ACTIVE  = 1
    DONE    = 2
    FAILED  = 3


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
    forwarded_at: float | None = None   # set when the study is forwarded to AI
    pending_review: bool = False
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    # End-to-end pipeline step states (6 nodes). The forward half is set as the
    # study is processed; the return half is set when the AI result comes back
    # (matched by alias_id across associations).
    steps: dict = field(default_factory=lambda: {s: StepState.PENDING for s in PipeStep})

    @property
    def elapsed(self) -> float:
        end = self.ended_at or time.monotonic()
        return end - self.started_at

    @property
    def done(self) -> bool:
        return self.stage in (StudyStage.DONE, StudyStage.BLOCKED, StudyStage.FAILED)

    @property
    def awaiting_result(self) -> bool:
        """A forwarded study still waiting on its AI result (return half not yet
        settled) and still within the grace window."""
        if not self.forwarded or self.stage != StudyStage.DONE:
            return False
        last = self.steps.get(PipeStep.RETURNED, StepState.PENDING)
        if last in (StepState.DONE, StepState.FAILED):
            return False
        if self.forwarded_at is None:
            return True
        return (time.monotonic() - self.forwarded_at) < _AI_RESULT_TIMEOUT

    @property
    def pipeline_complete(self) -> bool:
        """True when the FULL end-to-end pipeline has settled — including the AI
        return half for forwarded studies. Used to decide when a batch may
        collapse, so the stepper stays visible until results come back.

        A forwarded study whose AI result never comes back is considered settled
        once the grace window (``_AI_RESULT_TIMEOUT``) elapses — otherwise the
        batch would stay expanded forever and pin an active-panel slot."""
        if self.stage in (StudyStage.BLOCKED, StudyStage.FAILED):
            return True  # died early — nothing more will happen
        if self.stage != StudyStage.DONE:
            return False  # still in the forward half
        if not self.forwarded:
            return True  # not forwarded to AI → no return half expected
        last = self.steps.get(PipeStep.RETURNED, StepState.PENDING)
        if last in (StepState.DONE, StepState.FAILED):
            return True  # result came back and settled
        # No result yet — complete (collapse) only after the grace window.
        return not self.awaiting_result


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
        # A batch stays "active" (expanded, stepper visible) until every study's
        # FULL pipeline has settled — forward half AND the AI return half.
        return bool(self.studies) and all(s.pipeline_complete for s in self.studies)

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
        # alias_id → StudyState, so return-half result matching is O(1) instead of
        # scanning every association × study on each result event.
        self._by_alias: dict[str, StudyState] = {}
        self.global_anonymised = 0
        self.global_blocked = 0
        self.global_failed = 0
        self.started_at: float | None = None  # set by mark_started() after PIN/SCP ready
        self.warming = False  # True while the one-time pixel-model warmup runs
        self.warming_started_at: float | None = None  # when warmup began

    def mark_started(self) -> None:
        """Call once the agent is fully ready (PIN entered, SCP bound). Starts uptime."""
        with self._lock:
            self.started_at = time.monotonic()

    def set_warming(self, warming: bool) -> None:
        """Flag the one-time model warmup so the header can explain the brief pause."""
        with self._lock:
            self.warming = warming
            if warming and self.warming_started_at is None:
                self.warming_started_at = time.monotonic()

    # ── association lifecycle ─────────────────────────────────────────────────

    def begin_association(self, source_ae: str, total_files: int) -> int:
        """Register a new incoming association. Returns its assoc_id."""
        with self._lock:
            self._assoc_seq += 1
            seq = self._assoc_seq
            self._assocs.append(AssociationState(
                assoc_id=seq, source_ae=source_ae, total_files=total_files,
            ))
            self._evict_old_locked()
        return seq

    def _evict_old_locked(self) -> None:
        """Drop the oldest associations beyond the retention cap (lock held).

        Evicts from the front (oldest). Their studies' alias-index entries are
        removed too, so a result returning for a long-since-evicted study simply
        no-ops on the display (it still re-identifies/returns correctly — that
        path is ledger-driven, not tracker-driven)."""
        overflow = len(self._assocs) - _MAX_RETAINED_ASSOCS
        if overflow <= 0:
            return
        for a in self._assocs[:overflow]:
            for s in a.studies:
                if s.alias_id and self._by_alias.get(s.alias_id) is s:
                    del self._by_alias[s.alias_id]
        del self._assocs[:overflow]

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
            st = StudyState(
                study_uid=uid_short, modality=modality,
                total_files=total_files, stage=StudyStage.WAITING,
            )
            # Files have arrived → the first pipeline node is already done.
            st.steps[PipeStep.RECEIVED] = StepState.DONE
            a.studies.append(st)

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
                self._by_alias[alias_id] = s   # index for O(1) return-half matching
            if forwarded:
                s.forwarded = True
                if s.forwarded_at is None:
                    s.forwarded_at = time.monotonic()
            if pending_review:
                s.pending_review = True

            # Drive the forward-half pipeline nodes from the stage transitions.
            steps = s.steps
            if stage == StudyStage.ANONYMISING:
                steps[PipeStep.ANONYMISED] = StepState.ACTIVE
            elif stage in (StudyStage.UPLOADING, StudyStage.FORWARDING):
                steps[PipeStep.ANONYMISED] = StepState.DONE
                if stage == StudyStage.FORWARDING:
                    steps[PipeStep.FORWARDED] = StepState.ACTIVE
            elif stage == StudyStage.DONE:
                steps[PipeStep.ANONYMISED] = StepState.DONE
                if s.forwarded:
                    steps[PipeStep.FORWARDED] = StepState.DONE
            elif stage in (StudyStage.BLOCKED, StudyStage.FAILED):
                # Mark the node that was actually in-flight as failed, so the
                # stepper shows WHERE it died — not a later node that never ran.
                # Prefer a currently-ACTIVE node; otherwise fail the first node
                # still PENDING (the step that was about to run). A study BLOCKED
                # for residual PHI has ANONYMISED=DONE already, so this correctly
                # flags ANONYMISED-as-the-gate is done and leaves FORWARDED
                # untouched rather than falsely marking "Forwarded ✗".
                forward_half = (PipeStep.ANONYMISED, PipeStep.FORWARDED)
                active = next((st for st in forward_half
                              if steps[st] == StepState.ACTIVE), None)
                if active is not None:
                    steps[active] = StepState.FAILED
                elif stage == StudyStage.BLOCKED:
                    # Blocked at the PHI gate after anonymising — the anonymise
                    # node itself is the failure point.
                    steps[PipeStep.ANONYMISED] = StepState.FAILED

            if stage in (StudyStage.DONE, StudyStage.BLOCKED, StudyStage.FAILED):
                s.ended_at = time.monotonic()
                if stage == StudyStage.DONE:
                    self.global_anonymised += 1
                elif stage == StudyStage.BLOCKED:
                    self.global_blocked += 1
                elif stage == StudyStage.FAILED:
                    self.global_failed += 1

    def mark_result_step(self, alias_id: str, step: "PipeStep",
                         state: "StepState") -> None:
        """Update a return-half pipeline node for the study with this alias_id.

        The AI result returns in a SEPARATE association from the original image
        study; we locate the originating StudyState via the alias index (O(1)) and
        advance its stepper (AI Results → Re-identified → Returned to PACS). No-ops
        if the study was evicted or the agent restarted since forwarding — the
        re-identify/return data path is unaffected (it is ledger-driven)."""
        with self._lock:
            s = self._by_alias.get(alias_id)
            if s is not None:
                s.steps[step] = state

    def update_anon_progress(self, assoc_id: int, study_uid_short: str,
                             files_done: int) -> None:
        with self._lock:
            s = self._find_study(assoc_id, study_uid_short)
            if s:
                s.anon_done = files_done

    # ── snapshot for rendering (no lock held during render) ──────────────────

    def snapshot(self) -> tuple[list[AssociationState], dict]:
        with self._lock:
            # Copy each dataclass with dataclasses.replace (tracks fields
            # automatically — new fields won't be silently dropped), overriding
            # only the mutable containers (studies list, steps dict) to break the
            # shared-reference aliasing the render thread must not mutate. Much
            # cheaper than deepcopy; all other fields are immutable scalars.
            assocs = [
                replace(
                    a,
                    studies=[replace(s, steps=dict(s.steps)) for s in a.studies],
                )
                for a in self._assocs
            ]
            uptime = (time.monotonic() - self.started_at) if self.started_at is not None else 0.0
            warming_elapsed = (
                (time.monotonic() - self.warming_started_at)
                if (self.warming and self.warming_started_at is not None) else 0.0
            )
            stats = {
                "anonymised": self.global_anonymised,
                "blocked": self.global_blocked,
                "failed": self.global_failed,
                "uptime": uptime,
                "warming": self.warming,
                "warming_elapsed": warming_elapsed,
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


def _bar(done: int, total: int, width: int = 32, *,
         fill: str = _BAR_FILL, done_state: bool = False) -> Text:
    """Render a slim, modern progress bar.

    Uses a thin rounded track (heavy line) with a teal fill — far more subtle
    than a solid green block. A leading dot marks the current position while
    in-flight; a fully-filled bar reads as complete.
    """
    pct = (done / total) if total else 0.0
    pct = max(0.0, min(1.0, pct))
    filled = int(round(pct * width))
    empty = width - filled
    bar = Text()
    # Thin, elegant track: ━ (heavy horizontal) for fill, ─ (light) for the rest.
    bar.append("━" * filled, style=fill)
    if empty and not done_state:
        # subtle leading edge marker
        bar.append("╸", style=fill)
        empty -= 1
    bar.append("─" * max(0, empty), style=_BAR_TRACK)
    pct_style = _OK if pct >= 1.0 else "bold white"
    bar.append(f"  {pct * 100:5.1f}%", style=pct_style)
    return bar


def _render_stepper(steps: dict) -> Text:
    """Render the 6-node end-to-end pipeline stepper as a single line:

        ● Received ─── ● Anonymised ─── ◐ Forwarded ─── ○ AI Results ─── …

    Done = filled teal ●, active = pulsing amber ◐, pending = dim ○, failed = red ✗.
    Connectors are teal up to the frontier, dim beyond it.
    """
    GLYPH = {
        StepState.DONE:    (f"[{_ACCENT}]●[/]"),
        StepState.ACTIVE:  (f"[{_WARN}]◐[/]"),
        StepState.PENDING: (f"[{_CHROME}]○[/]"),
        StepState.FAILED:  (f"[{_BAD}]✗[/]"),
    }
    LABEL = {
        StepState.DONE:    _OK,
        StepState.ACTIVE:  _WARN,
        StepState.PENDING: _TEXT_DIM,
        StepState.FAILED:  _BAD,
    }
    line = Text()
    order = list(PipeStep)
    for i, step in enumerate(order):
        state = steps.get(step, StepState.PENDING)
        line.append_text(Text.from_markup(GLYPH[state]))
        line.append(" ")
        line.append(_PIPE_LABELS[step.value], style=LABEL[state])
        if i < len(order) - 1:
            # connector: teal if this node is done, dim otherwise
            conn_style = _ACCENT_DIM if state == StepState.DONE else _CHROME
            line.append("  ──  ", style=conn_style)
    return line


def _render_study(s: StudyState) -> Panel:
    mod = s.modality or "··"
    title_text = (
        f"[bold {_ACCENT}]{mod}[/]  [{_CHROME}]│[/]  [{_TEXT_DIM}]{s.total_files} files[/]"
        + (f"  [{_CHROME}]│[/]  [{_TEXT_DIM}]alias[/] [{_WARN}]{s.alias_id[:8]}[/]"
           if s.alias_id else "")
    )

    grid = Table.grid(padding=(0, 1))
    grid.add_column(ratio=1)

    # Progress bar row. Only a clean DONE fills to 100%; BLOCKED/FAILED show how
    # far the study actually got (anon_done) so the bar doesn't falsely read 100%.
    if s.stage == StudyStage.DONE:
        bar = _bar(s.total_files, s.total_files, fill=_BAR_FILL, done_state=True)
    elif s.stage in (StudyStage.BLOCKED, StudyStage.FAILED):
        bar = _bar(s.anon_done, s.total_files, fill=_BAD, done_state=True)
    else:
        bar = _bar(s.anon_done, s.total_files, fill=_BAR_FILL)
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
        elapsed = f"[{_TEXT_DIM}]{_fmt_elapsed(s.elapsed)}[/]"
        row_table = Table.grid(padding=(0, 2))
        row_table.add_column(ratio=1)
        row_table.add_column(justify="right")
        row_table.add_row(Text.from_markup(label), Text.from_markup(elapsed))
        grid.add_row(row_table)
    else:
        grid.add_row(Text.from_markup(_STAGE_LABEL.get(s.stage, "")))

    # End-to-end pipeline stepper (Received → … → Returned to PACS).
    grid.add_row(Text(""))
    grid.add_row(_render_stepper(s.steps))

    if s.stage == StudyStage.DONE:
        border = _ACCENT_DIM
    elif s.stage in (StudyStage.BLOCKED, StudyStage.FAILED):
        border = _BAD
    else:
        border = _CHROME
    return Panel(grid, title=title_text, title_align="left", box=ROUNDED,
                 border_style=border, padding=(0, 1), expand=True)


def _render_association_active(a: AssociationState) -> Panel:
    total = a.total_files or 1
    done = a.files_done

    content_parts = []

    # Batch-level progress bar
    bar_table = Table.grid(padding=(0, 1))
    bar_table.add_column(no_wrap=True)
    bar_table.add_column(ratio=1)
    bar_table.add_column(no_wrap=True, justify="right")
    bar_table.add_row(
        f"[{_TEXT_DIM}]progress[/]",
        _bar(done, total),
        f"[{_TEXT_DIM}]{done}/{total}[/]",
    )
    content_parts.append(bar_table)
    content_parts.append(Text(""))  # spacer

    # Per-study panels
    for s in a.studies:
        content_parts.append(Padding(_render_study(s), pad=(0, 0, 1, 0)))

    title = (
        f"[bold {_ACCENT}]▸ batch {a.assoc_id}[/]  [{_CHROME}]│[/]  "
        f"[{_TEXT_DIM}]from[/] [{_ACCENT}]{escape(a.source_ae)}[/]  [{_CHROME}]│[/]  "
        f"[{_TEXT_DIM}]{a.total_files} files[/]  [{_CHROME}]│[/]  "
        f"[{_TEXT_DIM}]{_fmt_elapsed(a.elapsed)}[/]"
    )
    return Panel(Group(*content_parts), title=title, title_align="left",
                 box=ROUNDED, border_style=_ACCENT, padding=(1, 2), expand=True)


def _render_association_complete(a: AssociationState) -> Panel:
    ok = sum(1 for s in a.studies if s.stage == StudyStage.DONE)
    blocked = sum(1 for s in a.studies if s.stage == StudyStage.BLOCKED)
    failed = sum(1 for s in a.studies if s.stage == StudyStage.FAILED)
    any_bad = bool(blocked or failed)

    summary_parts = [f"[{_OK}]{ok} anonymised[/]"]
    if blocked:
        summary_parts.append(f"[{_BAD}]{blocked} blocked[/]")
    if failed:
        summary_parts.append(f"[{_BAD}]{failed} failed[/]")
    summary_parts.append(f"[{_TEXT_DIM}]{_fmt_elapsed(a.elapsed)}[/]")

    # Completed batches collapse to a single slim line — no second progress bar,
    # no green fill. Just a quiet check and the tally.
    glyph = f"[{_BAD}]✗[/]" if any_bad else f"[{_ACCENT}]✓[/]"
    row = Table.grid(padding=(0, 2))
    row.add_column(no_wrap=True)
    row.add_column(ratio=1)
    row.add_row(glyph, Text.from_markup(f"  [{_CHROME}]·[/]  ".join(summary_parts)))

    title = (
        f"[{_TEXT_DIM}]▪ batch {a.assoc_id}[/]  [{_CHROME}]│[/]  "
        f"[{_TEXT_DIM}]from[/] [{_ACCENT_DIM}]{escape(a.source_ae)}[/]  [{_CHROME}]│[/]  "
        f"[{_TEXT_DIM}]{a.total_files} files[/]"
    )
    return Panel(row, title=title, title_align="left", box=ROUNDED,
                 border_style=_BAD if any_bad else _CHROME,
                 padding=(0, 2), expand=True)


def _render_header(stats: dict, listen_port: int, ae: str) -> Panel:
    uptime = _fmt_elapsed(stats["uptime"])
    anon = stats["anonymised"]
    blocked = stats["blocked"]
    failed = stats["failed"]

    # Top row: where we're listening + uptime.
    top = Table.grid(padding=(0, 2))
    top.add_column(style=_TEXT_DIM, justify="right")
    top.add_column()
    top.add_column(style=_TEXT_DIM, justify="right")
    top.add_column()
    top.add_row(
        "listening",
        f"[bold white]0.0.0.0:{listen_port}[/]  [{_CHROME}]·[/]  "
        f"[{_TEXT_DIM}]AE[/] [bold {_ACCENT}]{ae}[/]",
        "uptime", f"[bold white]{uptime}[/]",
    )

    # Stat row: muted labels, coloured numbers. failed is ALWAYS red (even at 0),
    # blocked amber when present else dim, anonymised soft-green.
    stat = Table.grid(padding=(0, 1))
    for _ in range(6):
        stat.add_column()
    stat.add_row(
        f"[{_OK}]●[/] [{_TEXT_DIM}]anonymised[/]", f"[bold {_OK}]{anon}[/]",
        f"[{_WARN if blocked else _CHROME}]●[/] [{_TEXT_DIM}]blocked[/]",
        f"[bold {_WARN if blocked else _TEXT_DIM}]{blocked}[/]",
        f"[{_BAD}]●[/] [{_TEXT_DIM}]failed[/]",
        f"[bold {_BAD}]{failed}[/]",
    )

    rows = [top, Text(""), stat]
    warming = stats.get("warming")
    if warming:
        # Prominent, unmissable banner while the one-time model load runs. A
        # spinner animates + an elapsed timer counts up so it's clearly "working",
        # not hung, and the operator can see roughly how long is left (~1 min).
        frame = _SPINNER[int(stats.get("uptime", 0) * 5) % len(_SPINNER)]
        elapsed = _fmt_elapsed(stats.get("warming_elapsed", 0.0))
        rows.append(Text(""))
        rows.append(Text.from_markup(
            f"[bold {_WARN}]{frame} STARTING UP — NOT YET PROCESSING[/]   "
            f"[{_TEXT_DIM}]{elapsed} / ~1:00[/]\n"
            f"   [{_WARN}]loading on-device redaction models (OCR + PII), one-time[/]\n"
            f"   [{_TEXT_DIM}]studies received now are queued — they process the "
            f"moment this finishes[/]"
        ))
    body = Group(*rows)
    # Amber border while warming so the whole panel signals "starting up".
    border = _WARN if warming else _ACCENT_DIM
    status_dot = f"[{_WARN}]●[/]" if warming else f"[{_ACCENT}]◆[/]"
    state = f"  [{_WARN}]· starting up[/]" if warming else ""
    return Panel(
        body,
        title=f"{status_dot} [bold white]RadiantShield[/] [{_TEXT_DIM}]Edge Agent[/]{state}",
        title_align="left", box=ROUNDED, border_style=border,
        padding=(1, 2), expand=True,
    )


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
                "WARNING": _WARN,
                "ERROR": _BAD,
                "CRITICAL": f"bold {_BAD}",
            }.get(record.levelname, _TEXT_DIM)
            line = (f"[{_CHROME}]{ts}[/]  "
                    f"[{level_style}]{escape(msg)}[/{level_style}]")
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
            "no events yet", style=_TEXT_DIM
        )
        return Panel(content, title=f"[{_TEXT_DIM}]activity[/]", title_align="left",
                     box=ROUNDED, border_style=_CHROME, padding=(0, 2), expand=True)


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
        self._stop_refresh = threading.Event()
        self._refresh_thread: threading.Thread | None = None

    # ── context manager ───────────────────────────────────────────────────────

    def __enter__(self) -> "AgentDisplay":
        self._install_log_handler()
        self._stop_refresh.clear()
        self._live = Live(
            self._render(),
            console=self._console,
            auto_refresh=False,   # we drive updates ourselves so uptime ticks
            vertical_overflow="visible",
        )
        self._live.__enter__()
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop, daemon=True, name="rs-display-refresh"
        )
        self._refresh_thread.start()
        return self

    def __exit__(self, *exc) -> None:
        # Stop the refresh thread FIRST and wait for it to finish so it can't be
        # mid-update (holding Rich's internal Live lock) while we tear the Live
        # context down — that race is what produced "RuntimeError: release
        # unlocked lock" on a second Ctrl-C.
        self._stop_refresh.set()
        live, self._live = self._live, None  # refresh loop now sees None
        t = self._refresh_thread
        if t is not None and t.is_alive():
            # Swallow a stray Ctrl-C arriving while we wait for the thread.
            while True:
                try:
                    t.join(timeout=1.0)
                    break
                except KeyboardInterrupt:
                    continue
        if live:
            # Both KeyboardInterrupt (BaseException) and any teardown error must
            # be swallowed here — a second Ctrl-C during Live teardown otherwise
            # crashes with "release unlocked lock".
            try:
                live.__exit__(*exc)
            except BaseException:  # noqa: BLE001 — best-effort teardown, never raise
                pass
        self._remove_log_handler()

    def _refresh_loop(self) -> None:
        interval = 1.0 / self._refresh
        while not self._stop_refresh.is_set():
            live = self._live
            if live is not None:
                try:
                    live.update(self._render(), refresh=True)
                except Exception:  # noqa: BLE001
                    pass
            self._stop_refresh.wait(interval)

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
            f"\n[{_TEXT_DIM}]■ stopped[/]  [{_CHROME}]·[/]  "
            f"[{_TEXT_DIM}]anonymised[/] [{_OK}]{stats['anonymised']}[/]  [{_CHROME}]·[/]  "
            f"[{_TEXT_DIM}]blocked[/] "
            f"[{_WARN if stats['blocked'] else _TEXT_DIM}]{stats['blocked']}[/]  [{_CHROME}]·[/]  "
            f"[{_TEXT_DIM}]failed[/] [{_BAD}]{stats['failed']}[/]"
        )
